"""Find apps (spec 7.3): the App Center's own apps first, then what the VNLF apps site has, from its read-only API.

An empty search shows the site's categories and featured apps. Typing asks the site 300 ms after the last key; every
request gets a number from the ResponseGate and only the newest request's answer is shown, so a slow answer never
replaces a newer one. Every call to the site blocks, so it runs in a thread. A page of an app is pushed on a
NavigationView: the catalog's apps use the page the picker has (detail.py), the site's apps site_detail.py.
"""

from __future__ import annotations

import threading
from collections.abc import Callable
from dataclasses import replace

from gi.repository import Adw, GLib, Gtk

from ..i18n import _, ngettext

from ..apps_api import ApiError, AppsApi, ResponseGate, SearchPage, SiteApp, SiteCategory, catalog_matches
from ..catalog import App, Catalog, flathub_app
from ..flathub import fetch_app
from .common import (JobProgress, background, boxed_list, clamp, generic_icon, label, open_uri, page_box, scrolled,
                     secondary, section, set_icon_file, themed_image)
from .detail import detail_content
from .jobs import JobState
from .rows import ICON_SIZE, StoreRow
from .site_detail import SiteDetailPage

DEBOUNCE_MS = 300


def _status_button(text: str, on_clicked: Callable[[], None]) -> Gtk.Button:
    button = Gtk.Button(label=text, halign=Gtk.Align.CENTER)
    button.add_css_class("pill")
    button.add_css_class("suggested-action")
    button.connect("clicked", lambda _button: on_clicked())
    return button


def error_page(error: ApiError, retry: Callable[[], None]) -> Adw.StatusPage:
    """No Internet connection, or the site not answering, with Try again."""

    if error.kind == "offline":
        page = Adw.StatusPage(icon_name="network-offline-symbolic", title=_("No Internet connection"),
                              description=GLib.markup_escape_text(_("Connect to Wi-Fi or a network cable, then try "
                                                                    "again.")))
    else:
        page = Adw.StatusPage(icon_name="dialog-warning-symbolic", title=_("The apps site is not answering"),
                              description=GLib.markup_escape_text(_("Try again in a moment.")))
    page.set_child(_status_button(_("Try again"), retry))
    return page


def job_app_id(catalog: Catalog, site: SiteApp) -> str:
    """The id a job names the site's app by: the catalog app's id, else the id of the Flathub app that installing it
    builds (window._site_app_action). No network."""

    app = catalog.app_for_site(site.flatpak_id, site.slug)
    if app is not None:
        return app.id
    return flathub_app(site.flatpak_id, name=site.name, summary=site.short_desc, size_mb=1,
                       website=site.website_url).id


class SiteRow(Gtk.ListBoxRow):
    """An app of the site: icon, name, one line, and Install, Installed or the download page at the right. Activating
    the row opens the app's page."""

    def __init__(self, site: SiteApp, *, installed: bool, on_flathub: Callable[[SiteApp, str], None],
                 job: tuple[str, int] | None = None) -> None:
        """job: (action, percent) while the app is being installed or removed: its progress takes the button's
        place."""

        super().__init__(activatable=True)
        self.site = site
        self.progress: JobProgress | None = None
        self.add_css_class("app-row")
        box = Gtk.Box(spacing=12)
        self.icon = generic_icon(ICON_SIZE)
        box.append(self.icon)
        column = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2, valign=Gtk.Align.CENTER, hexpand=True)
        column.append(label(site.name, "row-title", lines=1))
        if site.short_desc:
            column.append(secondary(site.short_desc, lines=1))
        box.append(column)
        if site.flatpak_id and job is not None:
            self.progress = JobProgress(compact=True)
            self.progress.set_job(*job)
            box.append(self.progress)
        elif site.flatpak_id and installed:
            status = secondary(_("Installed"), wrap=False, xalign=1.0)
            status.set_valign(Gtk.Align.CENTER)
            box.append(status)
        elif site.flatpak_id:
            box.append(self._button(_("Install"), lambda: on_flathub(site, "install"),
                                    _("Install %s") % site.name))
        elif site.download_url or site.website_url:
            url = site.download_url or site.website_url
            box.append(self._button(_("Open the download page"), lambda: open_uri(self, url),
                                    _("Open the page of %s where it is downloaded") % site.name))
        self.set_child(box)
        self.update_property([Gtk.AccessibleProperty.LABEL], [f"{site.name}. {site.short_desc}"])

    @staticmethod
    def _button(text: str, on_clicked: Callable[[], None], tooltip: str) -> Gtk.Button:
        button = Gtk.Button(label=text, valign=Gtk.Align.CENTER, tooltip_text=tooltip)
        button.add_css_class("tinted")
        button.connect("clicked", lambda _button: on_clicked())
        return button


class CategoryRow(Gtk.ListBoxRow):
    """A category of the site; its number of apps is filled in when the site has told it."""

    def __init__(self, category: SiteCategory) -> None:
        super().__init__(activatable=True)
        self.category = category.slug
        self.add_css_class("text-row")
        box = Gtk.Box(spacing=12)
        title = label(category.name, "row-title", lines=1)
        title.set_hexpand(True)
        box.append(title)
        self.count = secondary("", wrap=False, xalign=1.0)
        box.append(self.count)
        arrow = themed_image("go-next-symbolic")
        arrow.set_valign(Gtk.Align.CENTER)
        box.append(arrow)
        self.set_child(box)
        self.update_property([Gtk.AccessibleProperty.LABEL], [category.name])


class SearchView(Adw.Bin):
    def __init__(self, catalog: Catalog, api: AppsApi, *, installed: Callable[[], set[str]],
                 installed_flatpaks: Callable[[], set[str]], on_catalog_action: Callable[[App, str], None],
                 on_flathub: Callable[[SiteApp, str], None], monitor=None,
                 online: Callable[[], bool] | None = None) -> None:
        """installed: the catalog's installed app ids; installed_flatpaks: the Flatpak ids on this computer.
        on_catalog_action(app, "install" | "remove"); on_flathub(site app, "install" | "open" | "remove").
        monitor: the network monitor (Gio.NetworkMonitor) and online(): the window's network test. While the page says
        "No Internet connection", the network coming back asks the site again, as Try again does."""

        super().__init__()
        self.catalog = catalog
        self.api = api
        self._installed = installed
        self._installed_flatpaks = installed_flatpaks
        self._on_catalog_action = on_catalog_action
        self._on_flathub = on_flathub
        self.query = ""
        self.category = ""
        self.categories: list[SiteCategory] | None = None
        self.gate = ResponseGate()
        self.detail_gate = ResponseGate()
        # What the page shows, to draw it again (a new installed state, the next page of results).
        self._state: tuple | None = None
        self._counts: dict[str, int] = {}
        self._rebuild: Callable[[], Adw.NavigationPage] | None = None
        # Whether the open app is installed: the page is built again only when this changes.
        self._installed_now: Callable[[], bool] | None = None
        self._page_installed = False
        self._replacing = False
        # The job that installs or removes an app, shown on the rows and the open page of that app; the ids it names
        # (the lists are drawn again when they change, then only the percents move), the progress widgets of the
        # rows, and what puts the open page back to what the job says.
        self._job: JobState | None = None
        self._named: frozenset[str] = frozenset()
        # The apps of the job that ended, with its last (action, percent): they keep showing it until the installed
        # state is read again (refresh_installed), so no "Install" shows between the job's end and that.
        self._ended: dict[str, tuple[str, int]] = {}
        self._job_widgets: list[tuple[str, JobProgress]] = []
        self._detail_apply: Callable[[], None] | None = None
        self._silent = False
        self._timer = 0
        self._started = False
        self._offline_error = False
        self._online = online
        self._cat_lock = threading.Lock()
        self._cat_loading = False
        self._loaded: list[SiteCategory] | None = None
        self._category_rows: list[CategoryRow] = []

        self.entry = Gtk.SearchEntry(hexpand=True, placeholder_text=_("Search apps, accents are optional"))
        self.entry.update_property([Gtk.AccessibleProperty.LABEL], [_("Search apps")])
        self.entry.connect("changed", self._on_changed)
        self.entry.connect("activate", lambda _entry: self._search_now())
        self.entry.connect("stop-search", lambda _entry: self.entry.set_text(""))
        self.dropdown = Gtk.DropDown(model=Gtk.StringList.new([_("All categories")]),
                                     tooltip_text=_("Choose a category"))
        self.dropdown.connect("notify::selected", self._on_category_chosen)
        self.spinner = Gtk.Spinner(visible=False)
        bar = Gtk.Box(spacing=8)
        bar.append(self.entry)
        bar.append(self.dropdown)
        bar.append(self.spinner)
        header = Adw.HeaderBar()
        header.set_title_widget(clamp(bar, 560))

        self.stack = Gtk.Stack(transition_type=Gtk.StackTransitionType.CROSSFADE, transition_duration=150)
        loading = Gtk.Spinner(spinning=True, width_request=32, height_request=32, halign=Gtk.Align.CENTER,
                              valign=Gtk.Align.CENTER)
        self.stack.add_named(loading, "loading")
        view = Adw.ToolbarView()
        view.add_top_bar(header)
        view.set_content(self.stack)
        self.root_page = Adw.NavigationPage(title=_("Find apps"), tag="search", child=view)
        # Typing on the start page or the results goes to the search box; an app's page, pushed above, is not captured.
        self.entry.set_key_capture_widget(view)
        self.navigation = Adw.NavigationView()
        self.navigation.add(self.root_page)
        self.navigation.connect("popped", self._on_popped)
        self.set_child(self.navigation)
        if monitor is not None:
            monitor.connect("network-changed", self._on_network_changed)   # once for the view
        GLib.idle_add(self._first_look)

    def _on_network_changed(self, *_args) -> None:
        """The network came back while the offline page shows: the same retry as its Try again button, once."""

        if self._offline_error and self._online is not None and self._online() \
                and self.stack.get_visible_child_name() == "status":
            self._offline_error = False
            self._run()

    # Asking the site -------------------------------------------------------------------------

    def _first_look(self) -> bool:
        if not self._started:
            self._run()
        return False

    def search(self, text: str) -> None:
        """Look for text now (the entry waits 300 ms after the last key before it calls this)."""

        self._cancel_timer()
        self.query = text.strip()
        if self.entry.get_text() != text:
            self._silent = True
            self.entry.set_text(text)
            self._silent = False
        self._run()

    def open_category(self, slug: str) -> None:
        """Show the apps of one category of the site ("" for the whole site), whatever was typed."""

        self._cancel_timer()
        self.query = ""
        self.category = slug
        self._silent = True
        self.entry.set_text("")
        self._select_category()
        self._silent = False
        self._run()

    def focus_search(self) -> None:
        """Put the cursor in the search box, keeping what it says."""

        self._take_focus()

    def start_search(self, text: str) -> None:
        """Look for text in every category (a key typed on the picker): the box says it, the cursor after it."""

        self._cancel_timer()
        self.category = ""
        self._silent = True
        self.entry.set_text(text)
        self._select_category()   # puts the dropdown on "All categories"; it also ends the silence
        self._silent = False
        self._take_focus()
        # The same wait as for typing, so a second key typed at once joins the first in one search.
        self._timer = GLib.timeout_add(DEBOUNCE_MS, self._debounced)

    def _take_focus(self) -> None:
        """The box may not be on screen yet (the section was built a moment ago): ask again once the loop runs."""

        self.entry.get_delegate().grab_focus_without_selecting()
        GLib.idle_add(self._grab_again)

    def _grab_again(self) -> bool:
        self.entry.get_delegate().grab_focus_without_selecting()
        self.entry.set_position(-1)
        return False

    def _search_now(self) -> None:
        self.search(self.entry.get_text())

    def _on_changed(self, entry) -> None:
        if self._silent:
            return
        self._cancel_timer()
        self._timer = GLib.timeout_add(DEBOUNCE_MS, self._debounced)

    def _debounced(self) -> bool:
        self._timer = 0
        self.search(self.entry.get_text())
        return False

    def _cancel_timer(self) -> None:
        if self._timer:
            GLib.source_remove(self._timer)
            self._timer = 0

    def _on_category_chosen(self, *_args) -> None:
        if self._silent or self.categories is None:
            return
        index = self.dropdown.get_selected()
        self.category = self.categories[index - 1].slug if 0 < index <= len(self.categories) else ""
        self._cancel_timer()
        self.query = self.entry.get_text().strip()
        self._run()

    def _select_category(self) -> None:
        """The dropdown shows the chosen category, once the site has told its categories."""

        if self.categories is None:
            return
        index = next((i + 1 for i, c in enumerate(self.categories) if c.slug == self.category), 0)
        self._silent = True
        self.dropdown.set_selected(index)
        self._silent = False

    def _categories(self) -> list[SiteCategory]:
        """In a thread: the site's categories, asked once even when two threads want them."""

        with self._cat_lock:
            if self._loaded is None:
                self._loaded = self.api.categories()
            return self._loaded

    def _got_categories(self, categories: list[SiteCategory]) -> None:
        if self.categories is not None:
            return
        self.categories = categories
        names = [_("All categories")] + [category.name for category in categories]
        self._silent = True
        self.dropdown.set_model(Gtk.StringList.new(names))
        self._silent = False
        self._select_category()

    def _run(self, page: int = 1) -> None:
        """Ask the site for what the entry and the dropdown say; the answer is shown if no newer request came."""

        self._started = True
        self._offline_error = False
        token = self.gate.next_token()
        query, category = self.query, self.category
        self.spinner.set_visible(True)
        self.spinner.start()
        if self._state is None:
            self.stack.set_visible_child_name("loading")
        if self.categories is None and not self._cat_loading:
            self._cat_loading = True
            background(self._categories, self._categories_done)

        if not query and not category:
            def work():
                return self._categories(), self.api.featured()

            background(work, lambda result, error: self._browse_arrived(token, result, error))
        else:
            background(lambda: self.api.search(query, category, page),
                       lambda result, error: self._results_arrived(token, query, category, result, error))

    def _categories_done(self, result, error) -> None:
        self._cat_loading = False
        if error is None:
            self._got_categories(result)

    def _finished(self) -> None:
        self.spinner.stop()
        self.spinner.set_visible(False)

    def _failed(self, error: Exception) -> None:
        self._finished()
        self._state = None
        api_error = error if isinstance(error, ApiError) else ApiError("bad-answer", str(error))
        self._offline_error = api_error.kind == "offline"
        self._show(error_page(api_error, self._run), "status")

    def _browse_arrived(self, token: int, result, error) -> None:
        if not self.gate.accept(token):
            return
        if error is not None:
            self._failed(error)
            return
        categories, featured = result
        self._got_categories(categories)
        self._finished()
        self._state = ("browse", categories, featured)
        self._draw()
        self._load_counts(token, categories)

    def _results_arrived(self, token: int, query: str, category: str, result, error) -> None:
        if not self.gate.accept(token):
            return
        if error is not None:
            self._failed(error)
            return
        page: SearchPage = result
        self._finished()
        if page.page > 1 and self._state is not None and self._state[0] == "results":
            _kind, catalog_apps, site_apps, _page = self._state
            known = {app.slug for app in site_apps}
            new = [app for app in page.apps if app.slug not in known]
            catalog_apps, more = self._one_row_per_app(catalog_apps, new)
            self._state = ("results", catalog_apps, site_apps + more, page)
        else:
            catalog_apps = catalog_matches(self.catalog, query) if query and not category else []
            catalog_apps, site_apps = self._one_row_per_app(catalog_apps, page.apps)
            self._state = ("results", catalog_apps, site_apps, page)
        self._draw(keep_scroll=page.page > 1)

    def _one_row_per_app(self, catalog_apps: list[App], site_apps: list[SiteApp]) -> tuple[list[App], list[SiteApp]]:
        """A site app that is one of the catalog's apps (its Flatpak id is the catalog app's id or alias, or without a
        Flatpak id its slug is the catalog app's id) shows once, as the catalog app: its row goes, the catalog app
        takes its place when it is not listed already."""

        catalog_apps = list(catalog_apps)
        rest = []
        for site in site_apps:
            app = self.catalog.app_for_site(site.flatpak_id, site.slug)
            if app is None:
                rest.append(site)
            elif app not in catalog_apps:
                catalog_apps.append(app)
        return catalog_apps, rest

    def _load_counts(self, token: int, categories: list[SiteCategory]) -> None:
        """One question per category, one after the other, for the number of apps beside its name."""

        def work() -> None:
            for category in categories:
                if not self.gate.accept(token):
                    return
                try:
                    count = self.api.category_count(category.slug)
                except ApiError:
                    continue

                def deliver(slug=category.slug, count=count) -> bool:
                    if self.gate.accept(token):
                        self._counts[slug] = count
                        self._set_count(slug, count)
                    return False

                GLib.idle_add(deliver)

        threading.Thread(target=work, daemon=True).start()

    def _set_count(self, slug: str, count: int) -> None:
        for row in list(self._category_rows):
            if row.category == slug:
                self._show_count(row, count)

    def _show_count(self, row: CategoryRow, count: int) -> None:
        """The number of apps beside the category's name; a category without apps leaves the list."""

        if count > 0:
            row.count.set_label(ngettext("%d app", "%d apps", count) % count)
            return
        self._category_rows.remove(row)
        parent = row.get_parent()
        if parent is not None:
            parent.remove(row)

    # Drawing ---------------------------------------------------------------------------------

    def _show(self, widget: Gtk.Widget, name: str) -> None:
        old = self.stack.get_child_by_name(name)
        if old is not None:
            self.stack.remove(old)
        self.stack.add_named(widget, name)
        self.stack.set_visible_child_name(name)

    def _job_for(self, app_id: str) -> tuple[str, int] | None:
        """(action, percent) when the job names this app, else None."""

        state = self._job
        if state is None:
            return self._ended.get(app_id) if app_id else None
        if not app_id or app_id not in state.app_ids:
            return None
        return state.action or "install", state.percent

    def on_job_change(self, state: JobState | None) -> None:
        """The window's job changed: an app it installs or removes shows its progress where its button was, until the
        job ends."""

        if state is None and self._job is not None:
            self._ended = {app_id: (self._job.action or "install", self._job.percent) for app_id in self._job.app_ids}
        elif state is not None:
            self._ended = {}
        self._job = state
        named = frozenset(state.app_ids) if state is not None else frozenset(self._ended)
        changed = named != self._named
        self._named = named
        if changed and self._state is not None:
            self._draw(keep_scroll=True)
        else:
            for app_id, progress in self._job_widgets:
                job = self._job_for(app_id)
                if job is not None:
                    progress.set_job(*job)
        if self._detail_apply is not None:
            self._detail_apply()

    def refresh_installed(self) -> None:
        """What is installed changed (an install or removal finished): draw the lists and the open page again."""

        had_ended = bool(self._ended)
        self._ended = {}
        self._named = frozenset(self._job.app_ids) if self._job is not None else frozenset()
        if had_ended and self._detail_apply is not None:
            self._detail_apply()
        if self._state is not None:
            self._draw(keep_scroll=True)
        if self._rebuild is not None and self.navigation.get_visible_page().get_tag() == "detail":
            installed = self._installed_now()
            if installed != self._page_installed:   # the same state needs the same page, not new downloads
                self._page_installed = installed
                self._replace_detail(self._rebuild())

    def _draw(self, keep_scroll: bool = False) -> None:
        old = self.stack.get_child_by_name("page")
        self._job_widgets = []
        value = 0.0
        if keep_scroll and old is not None:
            value = old.get_vadjustment().get_value()
        self._category_rows: list[CategoryRow] = []
        kind = self._state[0]
        if kind == "browse":
            content = self._browse_content(self._state[1], self._state[2])
        else:
            content = self._results_content(*self._state[1:])
        if content is None:
            self._show(Adw.StatusPage(icon_name="system-search-symbolic", title=_("Nothing found"),
                                      description=GLib.markup_escape_text(_("Try other words, or pick a category."))),
                       "status")
            return
        scroller = scrolled(clamp(content))
        self._show(scroller, "page")
        if value:
            def restore() -> bool:
                scroller.get_vadjustment().set_value(value)
                return False

            GLib.idle_add(restore)

    def _browse_content(self, categories: list[SiteCategory], featured: list[SiteApp]) -> Gtk.Widget:
        box = page_box()
        listbox = boxed_list()
        for category in categories:
            if self._counts.get(category.slug) == 0:
                continue   # a category without apps is not listed
            row = CategoryRow(category)
            if category.slug in self._counts:
                self._show_count(row, self._counts[category.slug])
            self._category_rows.append(row)
            listbox.append(row)
        listbox.connect("row-activated", lambda _list, row: self.open_category(row.category))
        box.append(section(_("Categories"), listbox))
        featured = self._one_row_per_app([], featured)[1]   # the catalog's own apps are in the picker
        if featured:
            box.append(section(_("Featured apps"), self._site_list(featured)))
        return box

    def _results_content(self, catalog_apps: list[App], site_apps: list[SiteApp], page: SearchPage) -> Gtk.Widget | None:
        if not catalog_apps and not site_apps:
            return None
        box = page_box()
        if catalog_apps:
            installed = self._installed()
            listbox = boxed_list()
            for app in catalog_apps:
                row = StoreRow(app, app.id in installed,
                               on_install=lambda app_: self._on_catalog_action(app_, "install"),
                               on_remove=lambda app_: self._on_catalog_action(app_, "remove"),
                               job=self._job_for(app.id))
                if row.progress is not None:
                    self._job_widgets.append((app.id, row.progress))
                listbox.append(row)
            listbox.connect("row-activated", lambda _list, row: self.open_catalog_app(row.app))
            box.append(section(_("Available in App Center"), listbox))
        if site_apps:
            box.append(section(_("On the VNLF apps site"), self._site_list(site_apps)))
        if page.page < page.total_pages:
            more = Gtk.Button(label=_("See more"), halign=Gtk.Align.CENTER)
            more.add_css_class("tinted")
            more.connect("clicked", lambda _button: self._run(page.page + 1))
            box.append(more)
        return box

    def _site_installed(self, site: SiteApp) -> bool:
        if site.flatpak_id and site.flatpak_id in self._installed_flatpaks():
            return True
        app = self.catalog.app_for_site(site.flatpak_id, site.slug)
        return app is not None and app.id in self._installed()

    def _site_list(self, apps: list[SiteApp]) -> Gtk.ListBox:
        listbox = boxed_list()
        for site in apps:
            app_id = job_app_id(self.catalog, site) if site.flatpak_id else ""
            row = SiteRow(site, installed=self._site_installed(site), on_flathub=self._on_flathub,
                          job=self._job_for(app_id))
            if row.progress is not None:
                self._job_widgets.append((app_id, row.progress))
            listbox.append(row)
            if site.icon_url:
                self._load_icon(row)
        listbox.connect("row-activated", lambda _list, row: self.open_app(row.site))
        return listbox

    def _load_icon(self, row: SiteRow) -> None:
        def arrived(path, error) -> None:
            if error is None and row.get_root() is not None:
                set_icon_file(row.icon, path)

        background(lambda: self.api.icon_file(row.site.icon_url), arrived)

    # Pages of apps ---------------------------------------------------------------------------

    def _replace_detail(self, page: Adw.NavigationPage) -> None:
        self._replacing = True
        try:
            self.navigation.replace([self.root_page, page])
        finally:
            self._replacing = False

    def _on_popped(self, _view, _page) -> None:
        if not self._replacing:
            self.detail_gate.next_token()
            self._rebuild = None
            self._detail_apply = None

    def _push_detail(self, page: Adw.NavigationPage) -> None:
        if self.navigation.get_visible_page().get_tag() == "detail":
            self._replace_detail(page)
        else:
            self.navigation.push(page)

    def open_app(self, site: SiteApp) -> None:
        """The page of an app of the site: the page opens at once, with its details when the site has answered."""

        token = self.detail_gate.next_token()
        self._rebuild = None
        self._detail_apply = None
        self._push_detail(self._waiting_page(site.name))

        def arrived(result, error) -> None:
            if not self.detail_gate.accept(token):
                return
            if error is not None:
                api_error = error if isinstance(error, ApiError) else ApiError("bad-answer", str(error))
                self._replace_detail(self._error_detail(site, api_error))
                return

            if not result.app.icon_url and site.icon_url:
                # The page of one app has its icon among its media, not at the top: the list's icon does for it.
                result = replace(result, app=replace(result.app, icon_url=site.icon_url))

            app_id = job_app_id(self.catalog, result.app) if result.app.flatpak_id else ""

            def build() -> Adw.NavigationPage:
                page = SiteDetailPage(result, installed=self._site_installed(result.app),
                                      on_action=lambda action: self._on_flathub(result.app, action),
                                      fetch_size=fetch_app, fetch_shot=self.api.screenshot,
                                      fetch_icon=self.api.icon_file, job=self._job_for(app_id))
                self._detail_apply = lambda: page.set_job(self._job_for(app_id),
                                                          installed=self._site_installed(result.app))
                return page

            self._replace_detail(build())
            self._rebuild = build
            self._installed_now = lambda: self._site_installed(result.app)
            self._page_installed = self._installed_now()

        background(lambda: self.api.detail(site.slug), arrived)

    @staticmethod
    def _waiting_page(title: str) -> Adw.NavigationPage:
        view = Adw.ToolbarView()
        view.add_top_bar(Adw.HeaderBar())
        view.set_content(Gtk.Spinner(spinning=True, width_request=32, height_request=32, halign=Gtk.Align.CENTER,
                                     valign=Gtk.Align.CENTER))
        return Adw.NavigationPage(title=title, tag="detail", child=view)

    def _error_detail(self, site: SiteApp, error: ApiError) -> Adw.NavigationPage:
        view = Adw.ToolbarView()
        view.add_top_bar(Adw.HeaderBar())
        view.set_content(error_page(error, lambda: self.open_app(site)))
        return Adw.NavigationPage(title=site.name, tag="detail", child=view)

    def open_catalog_app(self, app: App) -> None:
        """The page of one of the App Center's own apps (the same page the picker shows)."""

        def build() -> Adw.NavigationPage:
            view = Adw.ToolbarView()
            view.add_top_bar(Adw.HeaderBar())
            action = self._catalog_action(app)
            self._detail_apply = lambda: self._fill_catalog_action(action, app)
            view.set_content(scrolled(clamp(detail_content(app, action))))
            return Adw.NavigationPage(title=app.name, tag="detail", child=view)

        self.detail_gate.next_token()
        self._push_detail(build())
        self._rebuild = build
        self._installed_now = lambda: app.preinstalled or app.id in self._installed()
        self._page_installed = self._installed_now()

    def _catalog_action(self, app: App) -> Gtk.Box:
        box = Gtk.Box(spacing=12, valign=Gtk.Align.CENTER)
        self._fill_catalog_action(box, app)
        return box

    def _fill_catalog_action(self, box: Gtk.Box, app: App) -> None:
        """What the page of a catalog app has at the right of its name: the job's progress, else Install, or Installed
        and Remove."""

        current = box.get_first_child()
        job = self._job_for(app.id)
        if job is not None and isinstance(current, JobProgress):
            current.set_job(*job)
            return
        while current is not None:
            box.remove(current)
            current = box.get_first_child()
        if job is not None:
            progress = JobProgress()
            progress.set_job(*job)
            box.append(progress)
        elif app.preinstalled or app.id in self._installed():
            status = secondary(_("Included") if app.preinstalled else _("Installed"), wrap=False)
            status.set_valign(Gtk.Align.CENTER)
            box.append(status)
            if not app.preinstalled:
                remove = Gtk.Button(label=_("Remove"), valign=Gtk.Align.CENTER)
                remove.add_css_class("tinted")
                remove.connect("clicked", lambda _button: self._on_catalog_action(app, "remove"))
                box.append(remove)
        else:
            install = Gtk.Button(label=_("Install"), valign=Gtk.Align.CENTER)
            install.add_css_class("suggested-action")
            install.connect("clicked", lambda _button: self._on_catalog_action(app, "install"))
            box.append(install)
