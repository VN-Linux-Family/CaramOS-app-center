"""Find apps (spec 7.3): the App Center's own apps first, then what the VNLF apps site has, from its read-only API.

An empty search shows the site's categories and featured apps. Typing asks the site 300 ms after the last key for what
the box shows, with the word an input method still holds (common.Preedit), and not again for the same words; every
request gets a number from the ResponseGate and only the newest request's answer is shown, so a slow answer never
replaces a newer one. Every call to the site blocks, so it runs in a thread. A page of an app is pushed on a
NavigationView: the catalog's apps use the page the picker has (detail.py), the site's apps site_detail.py.
"""

from __future__ import annotations

from collections.abc import Callable
from concurrent.futures import Future
from dataclasses import replace

from gi.repository import Adw, Gio, GLib, Gtk

from ..i18n import _, prefers_vietnamese

from .. import apt_apps, detect, malloc_tuning
from .. import sources as srcs
from ..availability import Unavailable
from ..apps_api import (ApiError, AppsApi, ResponseGate, SearchPage, SiteApp, SiteAppDetail, SiteCategory,
                        catalog_matches, site_app_of)
from ..catalog import App, Catalog, flathub_app
from ..flathub import fetch_app
from .categories import CategoryGrid, shown_categories
from .common import (FIND_APPS_WIDTH, JobProgress, Preedit, background, clamp, label, page_box, paragraph, scrolled,
                     secondary, section, unavailable_status, unavailable_text)
from .icons import IconLoader
from .detail import detail_content
from .reviews import catalog_parts, installed_changed, site_parts
from .jobs import JobState
from .site_detail import SiteDetailPage
from .source_choice import source_title
from .tiles import TILE_ICON_SIZE, AppTile, TileGrid, catalog_tile, site_tile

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

    app = catalog.app_for_site(site.flatpak_id, site.slug, site.app_center_id)
    if app is not None:
        return app.id
    return flathub_app(site.flatpak_id, name=site.name, summary=site.short_desc, size_mb=1,
                       website=site.website_url).id


def _on_main(handler: Callable[[object], None]) -> Callable[[object], None]:
    """A newer answer from the apps API comes from a pool thread: the handler runs in the main loop."""

    def newer(value) -> None:
        def deliver() -> bool:
            handler(value)
            return False

        GLib.idle_add(deliver)

    return newer


class _BrowseParts:
    """The answers the start page draws from. Each is None while pending, else ("ok", value) or ("err", error)."""

    def __init__(self, categories: list[SiteCategory] | None) -> None:
        self.categories = ("ok", categories) if categories is not None else None
        self.featured = self.home = None
        self.drawn = False

    def picks(self):
        """The featured apps when there are some, else the home page's picks (once both are known)."""

        if self.featured is None:
            return None
        if self.featured[0] == "ok" and self.featured[1]:
            return self.featured
        return self.home

    def shown(self) -> tuple:
        """(categories, picks) as the page would draw them: None for a part that is pending or failed."""

        return tuple(part[1] if part is not None and part[0] == "ok" else None
                     for part in (self.categories, self.picks()))

    def pending(self) -> bool:
        return self.categories is None or self.picks() is None

    def error(self) -> ApiError:
        """Why nothing could be shown: an offline answer from any part (the network coming back retries), else the
        categories' error."""

        errors = [part[1] for part in (self.categories, self.featured, self.home) if part is not None and part[0] == "err"]
        return next((e for e in errors if e.kind == "offline"), errors[0])


class SearchView(Adw.Bin):
    def __init__(self, catalog: Catalog, api: AppsApi, *, installed: Callable[[], set[str]],
                 installed_flatpaks: Callable[[], set[str]], on_catalog_action: Callable[[App, str], None],
                 on_flathub: Callable[[SiteApp, str], None], monitor=None,
                 online: Callable[[], bool] | None = None, icons: IconLoader | None = None,
                 load_apt_apps: Callable[[], list[apt_apps.AptApp]] | None = None,
                 on_ask: Callable[[str], None] | None = None, launcher_of: Callable[[App], str] | None = None,
                 on_page_closed: Callable[[Adw.NavigationPage], None] | None = None,
                 wait_until_shown: bool = False,
                 on_source_action: Callable[[App, srcs.Source, str, srcs.Source | None], None] | None = None,
                 twin_debs: Callable[[], set[str]] | None = None,
                 unavailable: Callable[[], Unavailable] | None = None) -> None:
        """installed: the catalog's installed app ids; installed_flatpaks: the Flatpak ids on this computer.
        on_catalog_action(app, "install" | "remove" | "report"); on_flathub(site app, "install" | "open" | "remove" |
        "report").
        monitor: the network monitor (Gio.NetworkMonitor) and online(): the window's network test. While the page says
        "No Internet connection", the network coming back asks the site again, as Try again does.
        icons: the window's icon loader; without one the view makes its own. load_apt_apps(): the Ubuntu archive's apps
        (apt_apps.load, blocking: it runs in a thread once); their matches show under the site's. on_ask(words): the
        "Ask for an app" section with the words typed, for a search that finds nothing or not the app wanted.
        launcher_of(app): the launcher that opens an installed catalog app ("" none known yet), for its Open button.
        on_page_closed(page): an app's page was closed with Back (the window's install links go back where they came
        from). wait_until_shown: built before it is opened (behind the picker), the view asks the site for its start
        page, and so loads its icons, only once it is on screen (owner 13/12: nothing is loaded ahead of time).
        on_source_action(app, source, action, installed source): Install, Open or Remove of one source of a catalog app
        with several (sources.py), or "switch" to it from the installed one; without it the page has no choice.
        twin_debs(): the installed packages of the catalog apps' Ubuntu sources, as the window read them last (else
        the view reads them itself, once per change).
        unavailable(): the sources that cannot be installed on this computer (availability.py), as far as known."""

        super().__init__()
        self.catalog = catalog
        self.api = api
        self.icons = icons or IconLoader(api.icon_file)
        self._installed = installed
        self._installed_flatpaks = installed_flatpaks
        self._desktops: set[str] | None = None   # the launchers on this computer, read when first needed
        self._on_catalog_action = on_catalog_action
        self._on_flathub = on_flathub
        self._launcher_of = launcher_of or (lambda _app: "")
        self._on_source_action = on_source_action
        self._read_twin_debs = twin_debs
        self._unavailable = unavailable or dict
        # The packages of the catalog apps' Ubuntu sources that are installed (read with the tiles and after a job).
        self._twin_debs: set[str] | None = None
        self._on_page_closed = on_page_closed
        self.query = ""
        self.category = ""
        self.categories: list[SiteCategory] | None = None
        self.gate = ResponseGate()
        self.detail_gate = ResponseGate()
        # What the page shows, to draw it again (the next page of results, a newer answer).
        self._state: tuple | None = None
        # Whether the open page of a site app shows the site's answer: a newer answer builds it again, scrolled where
        # it was.
        self._detail_shown = False
        self._replacing = False
        # The job that installs or removes an app, shown on the tiles and the open page of that app; the tiles on the
        # page (each with the id a job names its app by, and how to tell whether it is installed), which change in
        # place, and what puts the open page back to what the job says.
        self._job: JobState | None = None
        # The apps of the job that ended, with its last (action, percent): they keep showing it until the installed
        # state is read again (refresh_installed), so no "Install" shows between the job's end and that.
        self._ended: dict[str, tuple[str, int]] = {}
        # (a catalog app's tile has the app: its job is any of its sources' jobs)
        self._tiles: list[tuple[AppTile, str | App, Callable[[], bool]]] = []
        # The icon loader's number for the tiles on the page (IconLoader.new_draw): icons only older tiles asked for
        # are not fetched.
        self._icon_draw: int | None = None
        self._detail_apply: Callable[[], None] | None = None
        # The reviews on the pages of apps (ui/reviews.py ReviewsHub), set by the window; None: pages without them.
        self.reviews = None
        self._silent = False
        self._timer = 0
        self._started = False
        self._offline_error = False
        self._online = online
        self._cat_future: Future | None = None
        self._browse: _BrowseParts | None = None
        # The request whose results are on the page.
        self._results_token = 0
        # The query and category of the newest request, on its way or shown; None once it failed, so that the same
        # words ask again.
        self._asked: tuple[str, str] | None = None
        # The Ubuntu archive's apps once read, and which of the shown ones are installed (their packages).
        self._load_apt_apps = load_apt_apps
        self._on_ask = on_ask
        self._apt_apps: list[apt_apps.AptApp] | None = None
        self._apt_shown: dict[str, apt_apps.AptApp] = {}   # the archive apps of the results, by package
        self._apt_loading = False
        self._debs: set[str] = set()
        self._lang = "vi" if prefers_vietnamese() else "en"

        self.entry = Gtk.SearchEntry(hexpand=True, placeholder_text=_("Search apps, accents are optional"))
        self.entry.update_property([Gtk.AccessibleProperty.LABEL], [_("Search apps")])
        self.entry.connect("changed", self._on_changed)
        self.entry.connect("activate", lambda _entry: self._search_typed())
        # The word Lotus still holds in the box counts as typed: its changes wait like changes of the text.
        self.preedit = Preedit(self.entry, self._on_changed)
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
        self._first_map = 0
        if wait_until_shown:
            self._first_map = self.connect("map", self._on_first_map)
        else:
            GLib.idle_add(self._first_look)

    def _on_network_changed(self, *_args) -> None:
        """The network came back while the offline page shows: the same retry as its Try again button, once."""

        if self._offline_error and self._online is not None and self._online() \
                and self.stack.get_visible_child_name() == "status":
            self._offline_error = False
            self._run()

    # Asking the site -------------------------------------------------------------------------

    def _on_first_map(self, _view) -> None:
        self.shown()

    def shown(self) -> None:
        """The view is opened (the window's Find apps section): its start page comes, if it has not yet."""

        if self._first_map:
            self.disconnect(self._first_map)
            self._first_map = 0
            GLib.idle_add(self._first_look)

    def _first_look(self) -> bool:
        if not self._started:
            self._run()
        return False

    def _read_apt_apps(self) -> None:
        """The Ubuntu archive's apps, read once in a thread when the first search needs them (not for the start page or
        a category: they show only the site's apps); a search already on the page gets them when they come."""

        if self._load_apt_apps is None or self._apt_loading or self._apt_apps is not None:
            return
        self._apt_loading = True

        def done(result, error) -> None:
            self._apt_loading = False
            self._apt_apps = [] if error is not None else list(result)
            if self._state is not None and self._state[0] == "results":
                self._draw(keep_scroll=True)

        background(self._load_apt_apps, done, pool=self.api.pool)

    def _apt_matches(self, catalog_apps: list[App], site_apps: list[SiteApp]) -> list[SiteApp]:
        """The archive's apps for the query, without the ones already shown (same package, launcher or name)."""

        if not self._apt_apps or not self.query or self.category:
            return []
        # The catalog's own packages, the packages that tell an app is there (veyon-service) and the ones an app stands
        # for (Veyon Master): installing those from Ubuntu would clash with the App Center's version.
        packages = frozenset(
            [t for app in self.catalog.apps.values() if app.method == "apt" for t in app.targets]
            + [app.detect["deb"] for app in self.catalog.apps.values() if app.detect and app.detect.get("deb")]
            + [p for app in self.catalog.apps.values() for p in app.archive_packages]
            # The same app as a catalog app's: its page offers it as a source.
            + [p for app in self.catalog.apps.values() for p in app.ubuntu_packages])
        shown = {apt_apps.fold(app.name) for app in catalog_apps} | {apt_apps.fold(site.name) for site in site_apps}
        matched = apt_apps.matches(self._apt_apps, self.query, self._lang, skip=packages)
        self._apt_shown = {app.package: app for app in matched}
        found = [site_app_of(app, self._lang) for app in matched]
        found = [site for site in found if apt_apps.fold(site.name) not in shown]
        self._debs = detect.installed_debs([site.apt_package for site in found]) if found else set()
        return found

    def search(self, text: str) -> None:
        """Look for text now, and put it in the box if the box says something else. Typing does not come here: it looks
        for what the box shows (_search_typed)."""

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

        self._show_root()
        self._take_focus()

    def offer_box(self) -> None:
        """The cursor in the search box, keeping what it says, when the search page is on screen: an app's page left
        open above it stays."""

        if self.navigation.get_visible_page() is self.root_page:
            self._take_focus()

    def start_search(self, text: str) -> None:
        """Look for text in every category (the words of a search on Installed that found nothing, or none for a key
        typed on the picker): the box says it, with the cursor after it at once, so a key already on its way goes in
        after the text, not before it."""

        self._show_root()
        self._cancel_timer()
        self.category = ""
        self._silent = True
        self.entry.set_text(text)
        self._select_category()   # puts the dropdown on "All categories"; it also ends the silence
        self._silent = False
        self.entry.set_position(-1)
        self._take_focus()
        # The same wait as for typing, so a second key typed at once joins the first in one search. (Moving the cursor
        # may have reset an input method, whose word then ended and started a wait.)
        self._cancel_timer()
        self._timer = GLib.timeout_add(DEBOUNCE_MS, self._debounced)

    def start_typing(self) -> Gtk.Widget:
        """An empty search of every category with the cursor in the box, for a key typed on the picker. Returns the
        box's text widget: the window gives it that key (EventControllerKey.forward), so the key goes through the box's
        input method like the keys typed after it, and the box's changes search as typing in it does."""

        self.start_search("")
        return self.entry.get_delegate()

    def _show_root(self) -> None:
        """Back to the search page from an app's page left open (an install keeps the person on it): the search would
        run behind that page, and its box could not take the cursor."""

        if self.navigation.get_visible_page() is not self.root_page:
            self.navigation.pop_to_page(self.root_page)

    def _take_focus(self) -> None:
        """The box may not be on screen yet (the section was built a moment ago): ask again once the loop runs."""

        self.entry.get_delegate().grab_focus_without_selecting()
        GLib.idle_add(self._grab_again)

    def _grab_again(self) -> bool:
        """Not in the box yet: the cursor goes there, at the end. Already in it, nothing moves: the person may be typing,
        maybe in the middle of a Telex syllable, which moving the cursor would end (it resets the input method)."""

        text = self.entry.get_delegate()
        if not text.is_focus():
            text.grab_focus_without_selecting()
            self.entry.set_position(-1)
        return False

    def _on_changed(self, *_args) -> None:
        """The box's text or the word held in it changed: the search waits for the next key."""

        if self._silent:
            return
        self._cancel_timer()
        self._timer = GLib.timeout_add(DEBOUNCE_MS, self._debounced)

    def _debounced(self) -> bool:
        self._timer = 0
        self._search_typed()
        return False

    def _search_typed(self) -> None:
        """Look for what the box shows, the word the input method still holds included, in the chosen category (after
        the wait, and for Enter). The box is not written to: the word would be in it twice, as text and as the preedit.
        Nothing is asked when the newest request is for these words and this category, on its way or shown: the input
        method committing its word, or a space typed, leaves the words as they were."""

        self._cancel_timer()
        query = self.preedit.shown_text().strip()
        if (query, self.category) == self._asked:
            return
        self.query = query
        self._run()

    def _cancel_timer(self) -> None:
        if self._timer:
            GLib.source_remove(self._timer)
            self._timer = 0

    def _on_category_chosen(self, *_args) -> None:
        if self._silent or self.categories is None:
            return
        index = self.dropdown.get_selected()
        shown = shown_categories(self.categories)   # what the dropdown lists
        self.category = shown[index - 1].slug if 0 < index <= len(shown) else ""
        self._cancel_timer()
        self.query = self.entry.get_text().strip()
        self._run()

    def _select_category(self) -> None:
        """The dropdown shows the chosen category, once the site has told its categories."""

        if self.categories is None:
            return
        index = next((i + 1 for i, c in enumerate(shown_categories(self.categories)) if c.slug == self.category), 0)
        self._silent = True
        self.dropdown.set_selected(index)
        self._silent = False

    def _ask_categories(self, then: Callable[[object, Exception | None], None] | None = None) -> None:
        """Ask the categories on the API's pool, once at a time: a second ask joins the one in flight. They fill the
        dropdown; then(result, error) runs in the main loop after that."""

        future = self._cat_future
        if future is None or (future.done() and future.exception() is not None):
            try:
                future = self._cat_future = self.api.pool.submit(self.api.categories,
                                                                 on_newer=_on_main(self._categories_newer))
            except RuntimeError:   # the pool was shut down: the window was destroyed
                return

        def finished(done: Future) -> None:
            error = done.exception()
            result = None if error is not None else done.result()

            def deliver() -> bool:
                self._categories_done(result, error)
                if then is not None:
                    then(result, error)
                return False

            GLib.idle_add(deliver)

        future.add_done_callback(finished)

    def _categories_done(self, result, error) -> None:
        if error is None:
            self._got_categories(result)

    def _got_categories(self, categories: list[SiteCategory]) -> None:
        if self.categories is None:
            self._set_categories(categories)

    def _set_categories(self, categories: list[SiteCategory]) -> None:
        self.categories = categories
        names = [_("All categories")] + [category.name for category in shown_categories(categories)]
        self._silent = True
        self.dropdown.set_model(Gtk.StringList.new(names))
        self._silent = False
        self._select_category()   # the chosen category stays chosen, found by its slug

    def _categories_newer(self, categories: list[SiteCategory]) -> None:
        """The site's categories changed since the answer the page was drawn from: the dropdown and, while the start
        page shows, its grid say so."""

        if self.categories is None:   # the first answer is not in yet; the cache keeps this one
            return
        self._set_categories(categories)
        parts = self._browse
        if parts is not None and parts.categories is not None:
            parts.categories = ("ok", categories)
            if self._state is not None and self._state[0] == "browse":
                self._browse_refresh()

    def _run(self, page: int = 1) -> None:
        """Ask the site for what the entry and the dropdown say; the answer is shown if no newer request came."""

        self._started = True
        self._offline_error = False
        token = self.gate.next_token()
        query, category = self.query, self.category
        self._asked = (query, category)
        pool = self.api.pool
        self.spinner.set_visible(True)
        self.spinner.start()
        if self._state is None:
            self.stack.set_visible_child_name("loading")
        browsing = not query and not category
        if self.categories is None:
            self._ask_categories((lambda result, error: self._browse_part(token, "categories", result, error))
                                 if browsing else None)

        if browsing:
            self._browse = parts = _BrowseParts(self.categories)
            for name, call in (("featured", self.api.featured_only), ("home", self.api.home_picks)):
                background(lambda call=call, name=name: call(on_newer=_on_main(
                               lambda value, name=name: self._picks_newer(token, name, value))),
                           lambda result, error, name=name: self._browse_part(token, name, result, error), pool=pool)
            self._browse_refresh()   # the categories we already know draw at once
        else:
            if query and not category:
                self._read_apt_apps()
            newer = _on_main(lambda value: self._results_newer(token, query, category, value)) if page == 1 else None
            background(lambda: self.api.search(query, category, page, on_newer=newer),
                       lambda result, error: self._results_arrived(token, query, category, result, error), pool=pool)

    def _finished(self) -> None:
        self.spinner.stop()
        self.spinner.set_visible(False)

    def _failed(self, error: Exception) -> None:
        self._finished()
        self._state = None
        self._asked = None
        api_error = error if isinstance(error, ApiError) else ApiError("bad-answer", str(error))
        self._offline_error = api_error.kind == "offline"
        self._show(error_page(api_error, self._run), "status")

    def _browse_part(self, token: int, name: str, result, error) -> None:
        parts = self._browse
        if not self.gate.accept(token) or parts is None or getattr(parts, name) is not None:
            return   # an old request, or a part that is known already
        if error is not None:
            error = error if isinstance(error, ApiError) else ApiError("bad-answer", str(error))
        before = parts.shown()
        setattr(parts, name, ("err", error) if error is not None else ("ok", result))
        if parts.shown() == before and before != (None, None):   # nothing new to see: no redraw
            if not parts.pending():
                self._finished()
            return
        self._browse_refresh()

    def _picks_newer(self, token: int, name: str, value: list[SiteApp]) -> None:
        parts = self._browse
        if not self.gate.accept(token) or parts is None:
            return
        if getattr(parts, name) is None:   # its own answer is not in yet; the cache keeps this one
            return
        before = parts.shown()
        setattr(parts, name, ("ok", value))
        if parts.shown() != before:   # the home picks count only while featured is empty
            self._browse_refresh()

    def _browse_refresh(self) -> None:
        """Draw the start page from the parts known so far: the first draws it alone, the others redraw it in place. A
        part that failed is left out; all failing is the error page."""

        parts = self._browse
        known = parts.shown()
        if known != (None, None):
            self._state = ("browse", *known)
            if not parts.pending():
                self._finished()
            self._draw(keep_scroll=parts.drawn)
            parts.drawn = True
        elif not parts.pending():
            self._failed(parts.error())

    def _results_newer(self, token: int, query: str, category: str, page: SearchPage) -> None:
        """A newer page 1 of a search: it replaces the results only while they are still that search's page 1; one
        that comes before the search's own answer is dropped (the cache has it for the next time)."""

        if not self.gate.accept(token) or page.page != 1:
            return
        if self._results_token == token and self._state is not None and self._state[0] == "results" \
                and self._state[3].page == 1:   # its own answer is on the page; before that, the cache keeps this one
            self._results_arrived(token, query, category, page, None, newer=True)

    def _results_arrived(self, token: int, query: str, category: str, result, error, *, newer: bool = False) -> None:
        if not self.gate.accept(token):
            return
        if error is not None:
            self._failed(error)
            return
        self._results_token = token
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
        self._draw(keep_scroll=page.page > 1 or newer)

    def _one_row_per_app(self, catalog_apps: list[App], site_apps: list[SiteApp]) -> tuple[list[App], list[SiteApp]]:
        """A site app that is one of the catalog's apps (its Flatpak id is the catalog app's id or alias, or without a
        Flatpak id its slug is the catalog app's id) shows once, as the catalog app: its row goes, the catalog app
        takes its place when it is not listed already."""

        catalog_apps = list(catalog_apps)
        rest = []
        for site in site_apps:
            app = self.catalog.app_for_site(site.flatpak_id, site.slug, site.app_center_id)
            if app is None:
                rest.append(site)
            elif app not in catalog_apps:
                catalog_apps.append(app)
        return catalog_apps, rest

    # Drawing ---------------------------------------------------------------------------------

    def _show(self, widget: Gtk.Widget, name: str) -> None:
        old = self.stack.get_child_by_name(name)
        if old is not None:
            self.stack.remove(old)
            malloc_tuning.release_soon()   # the tiles before, with their icons
        self.stack.add_named(widget, name)
        self.stack.set_visible_child_name(name)

    def _catalog_job(self, app: App) -> tuple[str, int] | None:
        """The job of any source of a catalog app (its own id, its Flathub id, its Ubuntu package)."""

        for app_id in srcs.twin_ids(app):
            job = self._job_for(app_id)
            if job is not None:
                return job
        return None

    def _installed_keys(self, app: App) -> set[str]:
        """The keys of the app's sources that are installed (sources.installed_sources)."""

        if self._read_twin_debs is not None:
            self._twin_debs = self._read_twin_debs()
        elif self._twin_debs is None:
            packages = [p for a in self.catalog.apps.values() if a.method != "apt" for p in a.ubuntu_packages]
            self._twin_debs = detect.installed_debs(packages) if packages else set()
        found = srcs.installed_sources(srcs.sources_of(app), installed_ids=self._installed(),
                                       flatpaks=self._installed_flatpaks(), debs=self._twin_debs)
        return {source.key for source in found}

    def _why_unavailable(self, app: App, source_key: str) -> str:
        return self._unavailable().get((app.id, source_key), "")

    def _tile_unavailable(self, app: App) -> bool:
        """Whether the source that the tile's Install button takes (window._store_action) cannot be installed here."""

        return bool(self._why_unavailable(app, srcs.recommended(app).key))

    def _catalog_installed(self, app: App) -> bool:
        return app.preinstalled or app.id in self._installed() or bool(self._installed_keys(app))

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
        self._update_tiles()
        if self._detail_apply is not None:
            self._detail_apply()

    def refresh_installed(self, *, flatpaks_only: bool = False) -> None:
        """What is installed changed (an install or removal finished): the tiles and the buttons of the open page say
        it, in place. Nothing else on an app's page depends on it, so the page stays: no new downloads, the same
        scroll. flatpaks_only: only the Flatpak list was read again (Find apps opened), not the catalog's installed
        apps, so the apps of a job that ended keep showing its end until the window has read both (_detect_after)."""

        self._desktops = None
        if not flatpaks_only:
            self._ended = {}
            shown = [tile.site.apt_package for tile, _id, _inst in self._tiles
                     if getattr(tile, "site", None) is not None and tile.site.apt_package]
            self._debs = detect.installed_debs(shown) if shown else set()
            self._twin_debs = None
        self._update_tiles()
        if self._detail_apply is not None:
            self._detail_apply()

    def refresh_available(self) -> None:
        """What can be installed is known now, or changed: the tiles and the open page say it."""

        self._update_tiles()
        if self._detail_apply is not None:
            self._detail_apply()

    def _update_tiles(self) -> None:
        for tile, app_id, installed in self._tiles:
            # A catalog app's tile goes by any of its sources' jobs.
            job = self._catalog_job(app_id) if isinstance(app_id, App) else self._job_for(app_id)
            tile.set_state(installed(), job, isinstance(app_id, App) and self._tile_unavailable(app_id))

    def _draw(self, keep_scroll: bool = False) -> None:
        old = self.stack.get_child_by_name("page")
        self._tiles = []
        self._icon_draw = self.icons.new_draw()
        value = 0.0
        if keep_scroll and old is not None:
            value = old.get_vadjustment().get_value()
        kind = self._state[0]
        if kind == "browse":
            content = self._browse_content(self._state[1], self._state[2])
        else:
            content = self._results_content(*self._state[1:])
        if content is None:
            status = Adw.StatusPage(icon_name="system-search-symbolic", title=_("Nothing found"),
                                    description=GLib.markup_escape_text(
                                        _("Try other words, or ask the Vietnam Linux Family to look for this app.")
                                        if self._can_ask() else _("Try other words, or pick a category.")))
            if self._can_ask():
                status.set_child(_status_button(_("Ask for this app"), lambda: self._on_ask(self.query)))
            self._show(status, "status")
            return
        scroller = scrolled(clamp(content, FIND_APPS_WIDTH))
        self._show(scroller, "page")
        if value:
            def restore() -> bool:
                scroller.get_vadjustment().set_value(value)
                return False

            GLib.idle_add(restore)

    def _browse_content(self, categories: list[SiteCategory] | None, featured: list[SiteApp] | None) -> Gtk.Widget:
        box = page_box()
        if categories is not None:
            box.append(section(_("Categories"), CategoryGrid(categories, self.open_category)))
        featured = self._one_row_per_app([], featured or [])[1]   # the catalog's own apps are in the picker
        if featured:
            box.append(section(_("Featured apps"), self._site_grid(featured)))
        return box

    def _results_content(self, catalog_apps: list[App], site_apps: list[SiteApp], page: SearchPage) -> Gtk.Widget | None:
        archive = self._apt_matches(catalog_apps, site_apps)
        if not catalog_apps and not site_apps and not archive:
            return None
        box = page_box()
        if catalog_apps:
            grid = TileGrid()
            for app in catalog_apps:
                count = len(srcs.sources_of(app)) if self._on_source_action is not None else 1
                tile = catalog_tile(app, installed=self._catalog_installed(app), job=self._catalog_job(app),
                                    on_open=self.open_catalog_app,
                                    on_install=lambda app_: self._on_catalog_action(app_, "install"),
                                    hint=srcs.count_hint(count), unavailable=self._tile_unavailable(app))
                self._tiles.append((tile, app, lambda app=app: self._catalog_installed(app)))
                grid.append(tile)
            box.append(section(_("Available in App Center"), grid))
        if site_apps:
            box.append(section(_("On the VNLF apps site"), self._site_grid(site_apps)))
        if archive:
            box.append(section(_("In the Ubuntu software archive"), self._site_grid(archive)))
        if page.page < page.total_pages:
            more = Gtk.Button(label=_("See more"), halign=Gtk.Align.CENTER)
            more.add_css_class("tinted")
            more.connect("clicked", lambda _button: self._run(page.page + 1))
            box.append(more)
        elif self._can_ask():
            box.append(self._ask_line())
        return box

    def _can_ask(self) -> bool:
        return self._on_ask is not None and bool(self.query.strip())

    def _ask_line(self) -> Gtk.Widget:
        """Under the last results: not the app wanted? Ask for it."""

        line = Gtk.Box(spacing=12, halign=Gtk.Align.CENTER, margin_top=12)
        line.append(secondary(_("Not the app you need?"), wrap=False))
        button = Gtk.Button(label=_("Ask for an app"))
        button.connect("clicked", lambda _button: self._on_ask(self.query))
        line.append(button)
        return line

    def _site_installed(self, site: SiteApp) -> bool:
        if site.apt_package:
            return site.apt_package in self._debs
        if site.flatpak_id and site.flatpak_id in self._installed_flatpaks():
            return True
        app = self.catalog.app_for_site(site.flatpak_id, site.slug, site.app_center_id)
        if app is not None and app.id in self._installed():
            return True
        return self.installed_elsewhere(site)

    def installed_elsewhere(self, site: SiteApp) -> bool:
        """Installed another way under the same id: the packages of Flameshot and GNOME Calculator, which CaramOS
        includes, ship org.flameshot.Flameshot.desktop and org.gnome.Calculator.desktop. Find apps offered their
        Flatpak, a second copy."""

        if not site.flatpak_id or site.flatpak_id in self._installed_flatpaks():
            return False
        if self._desktops is None:
            self._desktops = {info.get_id() for info in Gio.AppInfo.get_all() if info.get_id()}
        return f"{site.flatpak_id}.desktop" in self._desktops

    def _tile_installed(self, site: SiteApp) -> bool:
        """A site tile says Installed only for an app it can install (one with a Flatpak id); the others offer their
        download page."""

        return bool(site.flatpak_id or site.apt_package) and self._site_installed(site)

    def _site_grid(self, apps: list[SiteApp]) -> TileGrid:
        grid = TileGrid()
        for site in apps:
            app_id = site.apt_package or (job_app_id(self.catalog, site) if site.flatpak_id else "")
            tile = site_tile(site, installed=self._tile_installed(site), job=self._job_for(app_id),
                             on_open=self.open_app, on_flathub=self._on_flathub)
            self._tiles.append((tile, app_id, lambda site=site: self._tile_installed(site)))
            grid.append(tile)
            if site.icon_url:
                self._load_icon(tile)
        return grid

    def _load_icon(self, tile: AppTile) -> None:
        loading = True   # a kept icon is given inside the call, before the tile is in a window

        def ready(texture) -> None:
            if loading or tile.get_root() is not None:
                tile.icon.set_from_paintable(texture)

        # The scale is the view's own: the new tile is not in a window yet.
        self.icons.load(tile.site.icon_url, TILE_ICON_SIZE, max(1, self.get_scale_factor()), ready,
                        draw=self._icon_draw)
        loading = False

    # Pages of apps ---------------------------------------------------------------------------

    def _replace_detail(self, page: Adw.NavigationPage) -> None:
        self._replacing = True
        try:
            self.navigation.replace([self.root_page, page])
        finally:
            self._replacing = False

    def _on_popped(self, _view, page) -> None:
        malloc_tuning.release_soon()   # the app's page, with its screenshots
        if not self._replacing:
            self.detail_gate.next_token()
            self._detail_shown = False
            self._detail_apply = None
            if self._on_page_closed is not None:
                self._on_page_closed(page)

    def show_page(self, page: Adw.NavigationPage) -> None:
        """A page of the window's (an install link's), in place of the open app's page or above the search."""

        self.detail_gate.next_token()
        self._detail_shown = False
        self._detail_apply = None
        self._push_detail(page)

    def launchers_changed(self) -> None:
        """The scan of the computer was read again: an app installed a moment ago may have its launcher now (Open)."""

        if self._detail_apply is not None:
            self._detail_apply()

    def _push_detail(self, page: Adw.NavigationPage) -> None:
        if self.navigation.get_visible_page().get_tag() == "detail":
            self._replace_detail(page)
        else:
            self.navigation.push(page)

    def open_app(self, site: SiteApp) -> None:
        """The page of an app of the site: the page opens at once, with its details when the site has answered."""

        token = self.detail_gate.next_token()
        self._detail_shown = False
        self._detail_apply = None
        if site.apt_package:   # an app of the Ubuntu archive: its page is all on this computer
            self._push_detail(self._waiting_page(site.name))
            known = self._apt_shown.get(site.apt_package)
            if known is not None:   # its description, screenshots and links, from the cache file (apt_apps.details)
                site = site_app_of(apt_apps.details(known), self._lang)
            self._show_detail(SiteAppDetail(app=site, screenshots=site.screenshots), site.apt_package)
            return
        self._push_detail(self._waiting_page(site.name))

        def show(result: SiteAppDetail, keep_scroll: bool = False) -> None:
            if not result.app.icon_url and site.icon_url:
                # The page of one app has its icon among its media, not at the top: the list's icon does for it.
                result = replace(result, app=replace(result.app, icon_url=site.icon_url))

            app_id = job_app_id(self.catalog, result.app) if result.app.flatpak_id else ""
            self._show_detail(result, app_id, keep_scroll=keep_scroll)

        def arrived(result, error) -> None:
            if not self.detail_gate.accept(token):
                return
            if error is not None:
                api_error = error if isinstance(error, ApiError) else ApiError("bad-answer", str(error))
                self._replace_detail(self._error_detail(site, api_error))
                return
            show(result)

        def newer(result: SiteAppDetail) -> None:
            """The site's page of this app changed: the open page is built again, at the same place, with the job."""

            if not self.detail_gate.accept(token):
                return
            # Before the request's own answer is on the page there is nothing to rebuild; the cache keeps this one.
            if self._detail_shown and self.navigation.get_visible_page().get_tag() == "detail":
                show(result, keep_scroll=True)

        background(lambda: self.api.detail(site.slug, on_newer=_on_main(newer)), arrived, pool=self.api.pool)

    def _show_detail(self, result: SiteAppDetail, app_id: str, *, keep_scroll: bool = False) -> None:
        """The page of a site app (or an app of the Ubuntu archive) in place of the waiting one."""

        value = getattr(self.navigation.get_visible_page(), "scroller", None) if keep_scroll else None
        value = value.get_vadjustment().get_value() if value is not None else 0.0
        rating, reviews = site_parts(self.reviews, result.app, lambda: self._site_installed(result.app))
        page = SiteDetailPage(result, installed=self._site_installed(result.app), rating=rating, reviews=reviews,
                              elsewhere=self.installed_elsewhere(result.app),
                              on_action=lambda action: self._on_flathub(result.app, action),
                              fetch_size=fetch_app, fetch_shot=self.api.screenshot,
                              icons=self.icons, icon_scale=max(1, self.get_scale_factor()),
                              job=self._job_for(app_id), pool=self.api.pool)
        self._replace_detail(page)
        self._detail_apply = lambda: (page.set_job(self._job_for(app_id), installed=self._site_installed(result.app),
                                                   elsewhere=self.installed_elsewhere(result.app)),
                                      installed_changed(reviews))
        self._detail_shown = True
        if value:
            def restore() -> bool:
                page.scroller.get_vadjustment().set_value(value)
                return False

            GLib.idle_add(restore)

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

    def open_catalog_app(self, app: App, *, note: str = "") -> Adw.NavigationPage:
        """The page of one of the App Center's own apps (the same page the picker shows). note: a sentence under it
        (an install link's: Flathub is set up first)."""

        token = self.detail_gate.next_token()
        view = Adw.ToolbarView()
        view.add_top_bar(Adw.HeaderBar())
        choice = None
        if self._on_source_action is not None and len(srcs.sources_of(app)) > 1:
            from .source_choice import SourceChoice

            self._twin_debs = None   # read again: the page says which source is installed
            choice = SourceChoice(app, installed=self._installed_keys(app),
                                  on_changed=lambda: self._fill_catalog_action(action, app, choice))
        action = Gtk.Box(spacing=12, valign=Gtk.Align.CENTER)
        action.notice = paragraph(label("", "paragraph"))   # why there is no Install button, when there is none
        self._fill_catalog_action(action, app, choice)
        rating, reviews = catalog_parts(self.reviews, app, lambda: self._catalog_installed(app))
        column = detail_content(app, action, on_report=lambda: self._on_catalog_action(app, "report"), rating=rating,
                                reviews=reviews, sources=choice, notice=action.notice)
        if note:
            column.append(paragraph(secondary(note, "paragraph")))
        view.set_content(scrolled(clamp(column)))
        page = Adw.NavigationPage(title=app.name, tag="detail", child=view)
        self._push_detail(page)
        self._detail_shown = False   # no newer answers: the catalog's pages do not come from the site
        self._detail_apply = lambda: (self._fill_catalog_action(action, app, choice), installed_changed(reviews))
        if choice is not None:
            self._ask_source_facts(app, choice, token)
        return page

    def _ask_source_facts(self, app: App, choice, token: int) -> None:
        """In the pool: what Flathub says about the app's Flathub source (its version, size, whether the developer
        checked it) and apt's version of its Ubuntu source; then the rows in the order those facts give."""

        flathub_id = next((s.app.flatpak_id for s in choice.sources if s.kind == srcs.FLATHUB), "")
        packages = [s.app.targets[0] for s in choice.sources if s.kind == srcs.UBUNTU and s.app.method == "apt"]

        def work():
            info = None
            if flathub_id:
                try:
                    info = fetch_app(flathub_id)
                except Exception:   # FlathubError, or an answer it could not read: the rows stay as they are
                    info = None
            versions = None
            if packages:
                from ..aptview import AptUnavailable, read_apt_views

                try:
                    versions = {name: view.candidate for name, view in read_apt_views(packages).items()}
                except AptUnavailable:
                    versions = None
            return info, versions

        def done(result, error) -> None:
            if error is not None or not self.detail_gate.accept(token):
                return
            info, versions = result
            if info is None and versions is None:
                return
            choice.set_facts(srcs.with_facts(
                srcs.sources_of(app), apt_versions=versions,
                flathub_version=info.version if info else "", flathub_size=info.installed_size if info else 0,
                flathub_verified=info.verified if info else None))

        background(work, done, pool=self.api.pool)

    def _fill_catalog_action(self, box: Gtk.Box, app: App, choice=None) -> None:
        """What the page of a catalog app has at the right of its name: the job's progress, else Install, or Installed
        and Remove. Drawn again only when one of these changed (a button keeps the keyboard focus). choice: the page's
        "Where to install from" section of an app with several sources: the buttons act on its chosen row."""

        if choice is not None:
            self._fill_source_action(box, app, choice)
            return
        current = box.get_first_child()
        job = self._job_for(app.id)
        installed = app.preinstalled or app.id in self._installed()
        launcher = self._launcher_of(app) if installed and job is None else ""
        why = "" if installed or job is not None else self._why_unavailable(app, srcs.OWN)
        shown = (job, installed, launcher, why)
        if getattr(box, "shown", None) == shown:
            return
        box.shown = shown
        box.notice.set_label(unavailable_text(app.name, why) if why else "")
        box.notice.set_visible(bool(why))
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
        elif installed:
            # Open, as on the pages of the site's apps (owner check 13/12); "Installed" says it until the launcher is
            # known, "Included" always.
            if app.preinstalled or not launcher:
                status = secondary(_("Included") if app.preinstalled else _("Installed"), wrap=False)
                status.set_valign(Gtk.Align.CENTER)
                box.append(status)
            if launcher:
                open_button = Gtk.Button(label=_("Open"), valign=Gtk.Align.CENTER)
                open_button.add_css_class("suggested-action")
                open_button.connect("clicked", lambda _button: self._on_catalog_action(app, "open"))
                box.append(open_button)
            if not app.preinstalled:
                remove = Gtk.Button(label=_("Remove"), valign=Gtk.Align.CENTER)
                remove.add_css_class("tinted")
                remove.connect("clicked", lambda _button: self._on_catalog_action(app, "remove"))
                box.append(remove)
        elif why:
            box.append(unavailable_status())
        else:
            install = Gtk.Button(label=_("Install"), valign=Gtk.Align.CENTER)
            install.add_css_class("suggested-action")
            install.connect("clicked", lambda _button: self._on_catalog_action(app, "install"))
            box.append(install)

    def _fill_source_action(self, box: Gtk.Box, app: App, choice) -> None:
        """The button of a page with sources: Install the chosen one; Open and Remove it when it is installed; or switch
        the app to it when another one is installed."""

        current = box.get_first_child()
        job = self._catalog_job(app)
        if job is None:
            choice.set_installed(self._installed_keys(app))
        chosen = choice.chosen
        installed = choice.installed_sources()
        launcher = self._source_launcher(app, chosen) if chosen.key in choice.installed and job is None else ""
        why = "" if chosen.key in choice.installed or job is not None else self._why_unavailable(app, chosen.key)
        shown = (job, chosen.key, tuple(s.key for s in installed), launcher, why)
        if getattr(box, "shown", None) == shown:
            return
        box.shown = shown
        box.notice.set_label(unavailable_text(app.name, why) if why else "")
        box.notice.set_visible(bool(why))
        if job is not None and isinstance(current, JobProgress):
            current.set_job(*job)
            return
        while current is not None:
            box.remove(current)
            current = box.get_first_child()
        act = self._on_source_action
        if job is not None:
            progress = JobProgress()
            progress.set_job(*job)
            box.append(progress)
        elif chosen.key in choice.installed:
            if not launcher:
                status = secondary(_("Installed"), wrap=False)
                status.set_valign(Gtk.Align.CENTER)
                box.append(status)
            else:
                open_button = Gtk.Button(label=_("Open"), valign=Gtk.Align.CENTER)
                open_button.add_css_class("suggested-action")
                open_button.connect("clicked", lambda _button: act(app, chosen, "open", None))
                box.append(open_button)
            remove = Gtk.Button(label=_("Remove"), valign=Gtk.Align.CENTER)
            remove.add_css_class("tinted")
            remove.connect("clicked", lambda _button: act(app, chosen, "remove", None))
            box.append(remove)
        elif why:
            box.append(unavailable_status())
        elif installed:
            old = installed[0]
            switch = Gtk.Button(label=_("Switch to this source"), valign=Gtk.Align.CENTER)
            switch.add_css_class("suggested-action")
            switch.set_tooltip_text(_("Install it from here, then remove the one from %s")
                                    % source_title(old))
            switch.connect("clicked", lambda _button: act(app, chosen, "switch", old))
            box.append(switch)
        else:
            install = Gtk.Button(label=_("Install"), valign=Gtk.Align.CENTER)
            install.add_css_class("suggested-action")
            install.connect("clicked", lambda _button: act(app, chosen, "install", None))
            box.append(install)

    def _source_launcher(self, app: App, source: srcs.Source) -> str:
        """The launcher that opens the app from this source: the catalog's for its own way, else the first of the
        twin's (its Flatpak's, its package's) that is in the menu."""

        if source.own:
            return self._launcher_of(app)
        return twin_launcher(source.app)


def twin_launcher(twin: App) -> str:
    """The first launcher in the menu of a source that is not the catalog's own way: the Flatpak's, else one of the
    package's (app_launchers.candidates); "" when none is there (yet)."""

    from .. import app_launchers

    for desktop_id in app_launchers.candidates(twin, arch=app_launchers.dpkg_arch()):
        try:
            info = Gio.DesktopAppInfo.new(desktop_id)
        except TypeError:
            info = None
        if info is not None and info.should_show():
            return desktop_id
    return ""
