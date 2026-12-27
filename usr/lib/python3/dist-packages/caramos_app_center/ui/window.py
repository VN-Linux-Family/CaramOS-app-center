"""Main window: a sidebar with four sections (shell.py) beside the open section (spec 7.1).

Suggestions holds the flow the App Center had before the sidebar, one page at a time (self.stack): loading,
offline, app picker, install (or remove) progress and done page, and the page a Windows installer opens
(windows_files.py and windowspage.py). The page an installer file opens (a .deb or an AppImage: local_files.py and
filepage.py) is an app's page of Find apps, like the page an install link of the VNLF app site opens (caramos-app://install/<id>,
links.py and linkpage.py) is an app's page of Find apps (owner check 13/12: in Suggestions it had no title and no back
button, and the sidebar said Suggestions). Find apps, Installed and Updates are built the first time they open. One
helper job runs at a time (jobs.py), and the scan of the computer starts in the background 2 s after the window
shows (inventory_store.py). What the buttons of Installed do is entry_actions.py's.
"""

from __future__ import annotations

import os
import subprocess
import sys
import threading
import time
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace

from gi.repository import Adw, Gdk, Gio, GLib, Gtk

from ..i18n import _, ngettext, ui_language

from .. import sources as srcs
from .. import (app_launchers, app_logs, app_reports, apt_apps, availability, firstrun, flatpak_ops, links, local_files,
               local_install, malloc_tuning, problem, session_env, updates, windows_files)
from ..availability import Unavailable
from ..catalog import App, Catalog, apt_app, data_dir, flathub_app
from .. import detect
from ..detect import flatpak_app_installed, flatpak_runtime_installed, installed_apps, installed_flatpaks
from ..flathub import FlathubApp, FlathubError, fetch_app, fetch_icon
from ..model import Tab
from ..picker_memory import PickerMemory, memory_file
from ..plan import suggested_ids
from .common import (MORE_APPS_SITE, app_icon, boxed_list, clamp, default_window_size, label, monitor_size, open_uri,
                     picture_fits, secondary)
from .account import AccountButton, AccountState
from .applist_actions import AppListActions
from .entry_actions import EntryActions
from .install import InstallView, Results
from .inventory_store import InventoryStore
from .jobs import JobController, JobState, finished_text
from .filepage import FileLook, file_error_page, file_loading_page, file_page
from .linkpage import flathub_page, loading_page, setup_note
from .report import Reporter
from .shell import SECTIONS, Sidebar, about_dialog, section_title
from .warning import ask_before_install
from .windowspage import Asking, Choice, windows_loading_page, windows_page
from .wizard import WizardView

MB = 1000 * 1000
# The sections of the sidebar that show the Installed list, and the page they share.
INSTALLED_PAGES = {"installed": "installed", "running": "installed", "system": "installed"}
# The Flathub apps a Windows file's page shows at most (each one is a question to Flathub).
MAX_FLATHUB_CHOICES = 6


def first_window_size() -> tuple[int, int]:
    """What the window opens at: fitted to the display's first monitor, 1080x760 when there is none."""

    display = Gdk.Display.get_default()
    size = monitor_size(display.get_monitors() if display is not None else None)
    return default_window_size(*size) if size else (1080, 760)


class MainWindow(Adw.ApplicationWindow):
    def __init__(self, application: Adw.Application, catalog: Catalog, *, page: str = "suggest", first_run: bool,
                 link: str | None = None, windows_file: str | None = None, app_list: str | None = None,
                 package_file: str | None = None) -> None:
        width, height = first_window_size()
        super().__init__(application=application, title=_("CaramOS App Center"), default_width=width,
                         default_height=height)
        # The widest pages (the picker, Running now with its Sort button) need about 425 px: in a narrower window the
        # window buttons and the right edge of the page are cut off. DESIGN.md: the smallest window shows every button.
        self.set_size_request(440, 480)
        self.catalog = catalog
        self.first_run = first_run
        self.installed: set[str] = set()
        self.install_view: InstallView | None = None
        self.wizard: WizardView | None = None
        self.hidden_install = False
        # Closed while a job of another section ran: it goes on with the window hidden, then says how it went.
        self.hidden_job = False
        self.running_action = "install"
        # The last install or removal, for asking VNLF for help when an app failed (problem.py).
        self.last_apps: list[App] = []
        self.last_logs: dict[str, list[str]] = {}
        self.last_reasons: dict[str, str] = {}
        self.last_codes: dict[str, str] = {}
        self.last_finished: datetime | None = None
        self.reopen_hint_shown = False
        # An install link waiting for the installed apps to be known or for an installation to finish.
        self.pending_link = link
        self.detected = False
        # The page a link page goes back to (the picker or the store), if a link came while one was open.
        self.link_back = ""
        # Each link fetched from Flathub gets a number: only the newest one's answer is shown.
        self.link_token = 0
        # The apps whose warning (ui/warning.py) the user answered with Install while this window is open.
        self.agreed: set[str] = set()
        # The suggestions this account unticked or removed: the picker does not tick them again (picker_memory.py).
        self.picker_memory = PickerMemory(memory_file())
        # A Windows file waiting like pending_link; the page it goes back to; the number of the newest look at one;
        # what its page shows (look, choices, asking), to show it again after an app's page.
        self.pending_windows_file = windows_file
        self.windows_back = ""
        self.windows_token = 0
        self.windows_state: tuple[windows_files.Look, list[Choice], Asking] | None = None
        # The app list file (.caramos-apps) the window was opened with, if any.
        self.pending_app_list = app_list
        # An installer file (.deb, AppImage) waiting like pending_link; the number of the newest look at one; what its
        # page shows, to show it again after the page of the catalog's version of the app.
        self.pending_package_file = package_file
        self.file_token = 0
        self.file_look: FileLook | None = None
        # Find apps, once opened or built behind the picker, and the Flatpak apps on this computer (its rows say which
        # are installed); whether the picker has asked for Find apps to be built behind it (_on_picker_map).
        self.search_view = None
        self.flatpaks: set[str] = set()
        # The installed packages of the catalog apps' Ubuntu sources (sources.py), read with self.installed.
        self.twin_debs: set[str] = set()
        self._twins_cache: dict[str, list] | None = None
        # What cannot be installed on this computer (availability.py). While apt is asked, the last Install clicked
        # waits for the answer, before the password (_when_available).
        self.unavailable: Unavailable = {}
        self._asking_apt = False
        self._waiting_for_apt: Callable[[], None] | None = None
        self._find_apps_asked = False
        # Installed and Updates, once opened.
        self.installed_view = None
        self.updates_view = None
        self.startup_view = None
        self.history_view = None
        self.cleanup_view = None
        self.requests_view = None
        self.help_view = None
        self._help_board = None
        self.lists_view = None

        # Suggestions, one page at a time; the sections built so far, in the order they opened; the open one.
        self.stack = Gtk.Stack(transition_type=Gtk.StackTransitionType.CROSSFADE, transition_duration=220)
        self.section_pages: dict[str, Gtk.Widget] = {}
        self.section = ""
        self.launches_watched = 0   # launched apps whose end _watch_launch still waits for
        # The section an installed app's page was opened from (History, Find apps): its back button goes there.
        self.back_section = ""
        self.sections = Gtk.Stack()
        self.content = Adw.NavigationPage(title=section_title("suggest"), child=self.sections)
        # The member's VNLF account (VNLF ID): suggesting apps for others, backups in the account (owner 2026-12-12).
        self.account = AccountState()
        self.account.connect(self._requests_follow_account)
        # Report this app (ui/report.py): the dialog of every app page and of the failures.
        self.reporter = Reporter(account_state=self.account,
                                 on_toast=lambda text: self.toasts.add_toast(Adw.Toast(title=text, timeout=6)),
                                 on_sent=self._report_sent)
        self.sidebar = Sidebar(on_section=self.show_section, on_job_clicked=self._on_job_clicked,
                               account=AccountButton(self.account), on_chosen=self._section_chosen)
        # 300 px from a 1000 px window: with the window buttons on the left (Xfce, some looks of Tùy biến), the
        # sidebar's header holds three of them and the menu, and at 260 px its title read "App Cen…".
        self.split = Adw.NavigationSplitView(min_sidebar_width=220, max_sidebar_width=300, sidebar_width_fraction=0.3,
                                             show_content=True)
        self.split.set_sidebar(Adw.NavigationPage(title=_("App Center"), child=self.sidebar))
        self.split.set_content(self.content)
        # Narrow windows fold into one column: the sidebar becomes the first page.
        narrow = Adw.Breakpoint.new(Adw.BreakpointCondition.parse("max-width: 640sp"))
        narrow.add_setter(self.split, "collapsed", True)
        self.add_breakpoint(narrow)
        self.toasts = Adw.ToastOverlay(child=self.split)
        self.set_content(self.toasts)
        # A key typed on the picker searches Find apps, with the focus in the picker, in the sidebar or nowhere: one
        # controller for the window, as the picker is built again after every install (named for the inspector).
        typing = Gtk.EventControllerKey(name="search-typing")
        typing.connect("key-pressed", self._on_key)
        self.add_controller(typing)

        self.jobs = JobController(self._on_job_change, application=application)
        # Whether a job is running, and the section it was started from (the job bar opens it).
        self.job_running = False
        self.job_section = "suggest"
        # What the buttons of Installed do, and the job one of them started; what the app list menu items do.
        self.entries = EntryActions(self)
        self.app_lists = AppListActions(self)
        self.inventory = InventoryStore()
        self.inventory.subscribe(self._on_inventory)
        self.scan_started = False

        about = Gio.SimpleAction.new("about", None)
        about.connect("activate", lambda *_args: about_dialog().present(self))
        self.add_action(about)
        for name, callback in (("export-list", self.app_lists.export), ("import-list", self.app_lists.choose)):
            action = Gio.SimpleAction.new(name, None)
            action.connect("activate", lambda *_args, callback=callback: callback())
            self.add_action(action)
        self.connect("close-request", self._on_close_request)
        self.connect("map", self._on_map)
        self.connect("destroy", self._end_life)   # a window destroyed without closing

        self.network = Gio.NetworkMonitor.get_default()
        self._offline_watched = False
        self.result_toast: Adw.Toast | None = None   # how the last job went (_report_change)
        self._apps_api_cached = None
        self._show_loading()
        # The autostarted picker opens on the picker, whatever page was asked for.
        self.show_section("suggest" if first_run else page)
        self._detect_installed()
        self._count_answers()

    def _requests_follow_account(self, member) -> None:
        """Signed out (or another account) before "Ask for an app" was opened: the account's requests leave the list
        here; once open, the section does it (and asks the site for the new account's)."""

        if self.requests_view is not None:
            return
        from ..app_requests import Store

        email = member.email if member is not None else ""
        try:
            for store in (Store.load(), app_reports.ReportStore.load()):
                if store.keep_account(email):
                    store.save()
        except OSError:
            return
        self._count_answers()

    def _count_answers(self) -> None:
        """The answers to "Ask for an app" and to the reports (Report this app) not seen yet, on the sidebar (the login
        check may have brought some)."""

        from ..app_requests import Store

        try:
            unseen = Store.load().news() + len(app_reports.ReportStore.load().unseen())
        except OSError:
            unseen = 0
        if self.section != "requests":
            self.sidebar.set_request_count(unseen)

    @property
    def help_board(self):
        """What the apps site says about the requests of others (help_board.py), kept with the site's other answers."""

        if self._help_board is None:
            from ..help_board import HelpBoard

            self._help_board = HelpBoard(self.apps_api.cache, self.apps_api.file, http=self.account.http)
        return self._help_board

    def _count_help(self) -> None:
        """How many requests of others wait, on the sidebar: from the computer's copy of the list, read again first
        when it is older than COUNT_FRESH. The section itself keeps the number once it is open."""

        from ..app_requests import Store
        from ..help_board import COUNT_FRESH
        from .common import background

        def counted(board, _error) -> None:
            if board is not None and self.help_view is None:
                self.sidebar.set_help_count(len(board.for_others({r.id for r in Store.load().requests})))

        counted(self.help_board.kept_board(), None)
        if not self.help_board.board_is_fresh(COUNT_FRESH):
            background(self.help_board.read_board, counted)

    # Sections --------------------------------------------------------------------------------

    def show_suggest_as(self, name: str) -> None:
        """Suggestions' pages for the work of another section: installing a backup uses Suggestions' install pages but
        belongs to Back up apps, so the sidebar and the title say that section. Its row still opens its own page."""

        self.show_section("suggest")
        self.sidebar.select(name)
        self.content.set_title(section_title(name))

    def show_section(self, name: str) -> None:
        """Open a section of the sidebar; each one is built the first time it opens, Find apps maybe before
        (_build_find_apps)."""

        if name not in SECTIONS:
            raise ValueError(f"no section {name!r}")
        self.back_section = ""
        # Installed, Running now and System parts are one list (installed.py) seen three ways.
        built = INSTALLED_PAGES.get(name, name)
        fresh = built not in self.section_pages
        page = self._built_section(built)
        self.section = name
        if name == "search":
            self.search_view.shown()   # built behind the picker, it asked the site for nothing yet
        if name == "search" and not fresh:
            self._refresh_flatpaks()   # what was installed meanwhile
        if built == "installed":
            self.installed_view.set_mode(name)
            self.installed_view.refresh()   # every time the section opens: the memory in use is measured then
        if name == "startup" and not fresh:
            self.startup_view.refresh()   # what changed meanwhile, here or in another app
        if name == "history" and not fresh:
            self.history_view.refresh()   # Install again only for what is not back on the computer
        if name == "cleanup" and not fresh:
            self.cleanup_view.refresh()   # measured again: other apps fill the disk too
        if name == "requests":
            self.requests_view.refresh()   # what the apps site answered meanwhile
            self._refresh_flatpaks()   # a found Flathub app installed already shows Open
        if name == "help":
            self.help_view.refresh()   # the list again when the computer's copy is old
        if name == "lists":
            self.lists_view.refresh()   # the account's backups, saved meanwhile on another computer too
        self.sections.set_visible_child(page)
        malloc_tuning.release_soon()   # what the section before let go (its rows and icons are off screen now)
        self.content.set_title(section_title(name))
        self.sidebar.select(name)
        self.split.set_show_content(True)
        if name == "suggest" and self.detected and self.stack.get_visible_child_name() == "loading":
            # The window opened on another section, so the picker was left for now.
            self.show_wizard()

    def _built_section(self, name: str) -> Gtk.Widget:
        """The page of a section, built and added to the sections the first time it is needed: not shown."""

        page = self.section_pages.get(name)
        if page is None:
            page = self._section_page(name)
            self.section_pages[name] = page
            self.sections.add_named(page, name)
        return page

    def _section_page(self, name: str) -> Gtk.Widget:
        if name == "suggest":
            return self.stack
        return {"search": self._search_page, "installed": self._installed_page, "updates": self._updates_page,
                "startup": self._startup_page, "history": self._history_page,
                "cleanup": self._cleanup_page, "lists": self._lists_page, "requests": self._requests_page,
                "help": self._help_page}[name]()

    def _requests_page(self) -> Gtk.Widget:
        from .requests import RequestsView

        self.requests_view = RequestsView(on_install=lambda link: self.open_link(link, back="requests"),
                                          on_seen=self.sidebar.set_request_count, account_state=self.account,
                                          on_open=self._open_own_request,
                                          add_toast=self.toasts.add_toast, opener=self._installed_opener)
        return self.requests_view

    def _help_page(self) -> Gtk.Widget:
        from .help_board import HelpView

        def on_store() -> None:
            if self.requests_view is not None:
                self.requests_view.store_changed()
            else:
                self._count_answers()

        self.help_view = HelpView(self.help_board, account_state=self.account,
                                  search_apps=lambda query: self.apps_api.search(query).apps,
                                  on_install=lambda link: self.open_link(link, back="help"),
                                  on_count=self.sidebar.set_help_count, on_store=on_store,
                                  on_back=self.show_section,
                                  on_toast=lambda text: self.toasts.add_toast(Adw.Toast(title=text)))
        return self.help_view

    def _open_own_request(self, request) -> None:
        """A row of Ask for an app: the request's page, with the comments people wrote."""

        self.show_section("help")
        self.help_view.open_own(request)

    def _installed_opener(self, install_id: str):
        """What opens the app of an install link's id (a catalog id or a Flathub id) when it is installed, None when it
        is not or nothing in the menu opens it: an answer of "Ask for an app" for an app installed already shows Open."""

        app = self.catalog.apps.get(install_id) or self.catalog.app_for_flathub_id(install_id)
        if app is not None:
            if not (app.preinstalled or app.id in self.installed):
                return None
            launcher = self.catalog_launcher(app)
            return (lambda: self._launch(launcher, app_reports.subject_of_app(app))) if launcher else None
        # A Flathub id names the app's menu entry, from Flathub or from Ubuntu's package of the same app (Flameshot's
        # org.flameshot.Flameshot.desktop): either way the app is here, and installing the other copy is not wanted.
        launcher = f"{install_id}.desktop"
        info = _desktop_app(launcher)
        return (lambda: self._launch(launcher)) if info is not None and info.should_show() else None

    def _installed_changed(self) -> None:
        if self.requests_view is not None:
            self.requests_view.installed_changed()

    def ask_for_app(self, name: str) -> None:
        """From Find apps, when a search finds nothing: the "Ask for an app" form with the words typed there."""

        self.show_section("requests")
        self.requests_view.ask(name)

    def _entry_of_autostart(self, file_name: str):
        inventory = self.inventory.inventory
        if inventory is None:
            return None
        return next((entry for entry in inventory.entries if file_name in entry.autostart), None)

    def _lists_page(self) -> Gtk.Widget:
        from .listspage import ListsView

        self.lists_view = ListsView(account_state=self.account,
                                    on_back_up=lambda done: self.app_lists.export_to_account(self.account, done),
                                    on_install=self.app_lists.open_text, on_auto=self._auto_backup_switched)
        return self.lists_view

    def _cleanup_page(self) -> Gtk.Widget:
        from .cleanup import CleanupView

        names = {flatpak: app.name for app in self.catalog.apps.values()
                 for flatpak in (app.flatpak_id, app.flathub_alias, str((app.detect or {}).get("flatpak") or "")) if flatpak}
        self.cleanup_view = CleanupView(run_job=self._run_cleanup_job,
                                        on_toast=lambda text: self.toasts.add_toast(Adw.Toast(title=text)),
                                        names=names)
        return self.cleanup_view

    def _run_cleanup_job(self, steps, title: str, on_done) -> bool:
        """Cleanup's work with the password (pkg-remove, apt-clean, flatpak-unused), as Updates runs its own."""

        def done(result) -> None:
            if result.cancelled:
                self.toasts.add_toast(Adw.Toast(title=_("Authentication was cancelled. Nothing was changed.")))
                return
            self.inventory.load(updates="local")   # Installed, Updates and History show what went
            on_done(result.ok)

        return self.jobs.start(steps, title=title, entry_ids=(), on_done=done)

    def _history_page(self) -> Gtk.Widget:
        from .history import HistoryView

        self.history_view = HistoryView(self.inventory, self.catalog, installed=lambda: self.installed,
                                        on_open_entry=self._open_entry_page, on_open_app=self._open_catalog_page,
                                        on_install_package=self._install_package_again)
        return self.history_view

    def _open_entry_page(self, entry) -> None:
        """An installed app's page, opened from another section: it lives in Installed (or System parts), and its back
        button goes back to that section. Up to 1.3.1 it went to the Installed list (11/12: from History)."""

        came_from = self.section
        self.show_section("system" if entry.tab is Tab.SYSTEM else "installed")
        self.entries.open_entry(entry)
        if came_from and came_from not in INSTALLED_PAGES:
            self.back_section = came_from

    def _entry_page_closed(self, navigation, _page) -> None:
        """Back from an entry page: to the section it was opened from, if any."""

        if self.back_section and navigation.get_visible_page() is self.installed_view.root_page:
            self.show_section(self.back_section)

    def _open_catalog_page(self, app) -> None:
        """A catalog app's page in Find apps: its Install button, warnings and notes."""

        self.show_section("search")
        self.search_view.open_catalog_app(app)

    def _install_package_again(self, package: str, name: str) -> None:
        """History's Install again for an app of the Ubuntu archive, as Find apps installs one."""

        app = apt_app(package, name=name, summary="")

        def after(results: Results | None) -> None:
            self.show_wizard(selection=self.wizard.selection if self.wizard is not None else None)
            if results is not None:
                self._report_change(app, "install", results)

        self._start_install([app], "install", after, helper_action="pkg-install", helper_args=[app.id],
                            groups={"packages": [app.id]}, stay=True)

    def _startup_page(self) -> Gtk.Widget:
        from .startup import StartupView

        self.startup_view = StartupView(on_toast=lambda text: self.toasts.add_toast(Adw.Toast(title=text)),
                                        entry_of=self._entry_of_autostart, on_open_entry=self._open_entry_page)
        return self.startup_view

    def _search_page(self) -> Gtk.Widget:
        from .icons import IconLoader
        from .reviews import ReviewsHub
        from .search import SearchView   # with the section, not with the window

        api = self.apps_api
        self.icon_loader = IconLoader(api.icon_file)   # one for the window: its icons are decoded once
        self.search_view = SearchView(self.catalog, api, installed=lambda: self.installed,
                                      installed_flatpaks=lambda: self.flatpaks, on_catalog_action=self._store_action,
                                      on_flathub=self._site_app_action, monitor=self.network,
                                      online=self._online, icons=self.icon_loader,
                                      load_apt_apps=lambda: apt_apps.load(updates.cache_dir(Path.home(), os.environ),
                                                                            lang=ui_language()),
                                      on_ask=self.ask_for_app, launcher_of=self.catalog_launcher,
                                      on_page_closed=self._link_page_closed, wait_until_shown=True,
                                      on_source_action=self._source_action, twin_debs=lambda: self.twin_debs,
                                      unavailable=lambda: self.unavailable)
        # Reviews on the pages of apps (ui/reviews.py), with the window's account and Report this app.
        self.search_view.reviews = ReviewsHub(account=self.account, catalog=self.catalog, api=api,
                                              reporter=self.reporter)
        self._refresh_flatpaks()
        return self.search_view

    @property
    def apps_api(self):
        """The window's one AppsApi, made when first needed: Find apps, the install links and the other sections share
        its pool and its answers."""

        if self._apps_api_cached is None:
            self._apps_api_cached = self._apps_api()
        return self._apps_api_cached

    def _apps_api(self):
        from .. import updates
        from ..apps_api import ApiCache, AppsApi

        # The version is asked (dpkg-query) by the first request, in the API's pool: this runs in the main loop.
        return AppsApi(ApiCache(updates.cache_dir(Path.home(), os.environ) / "api"), lang=ui_language(),
                       version=problem._version)

    def _find_apps(self) -> None:
        """The picker's "Find other apps" link: Find apps, with the cursor in the search box."""

        self.show_section("search")
        self.search_view.focus_search()

    def _section_chosen(self, name: str) -> None:
        """Find apps clicked in the sidebar: the cursor goes in its search box, so typing searches at once (it went
        nowhere, the focus staying on the row). Not for a row the arrow keys only pass: they stay in the sidebar."""
        if name == "help":
            self.help_view.show_list()   # from a request's page, the row goes back to the list

        if name == "search" and self.search_view is not None:
            self.search_view.offer_box()

    def _search_for(self, text: str) -> None:
        """A search on Installed that found nothing: Find apps, searching every category for its words."""

        self.show_section("search")
        self.search_view.start_search(text)

    def _on_key(self, controller: Gtk.EventControllerKey, keyval: int, _keycode: int, state: Gdk.ModifierType) -> bool:
        """A printable key (not a space) with no Control, Alt or Super, typed while the picker takes keys: Find apps
        searches every category for what the person types. The key itself goes to the search box, as a search box's own
        key capture does: it goes through the box's input method like the keys after it, so a Telex syllable can start
        with it (Telex "dd" gives d with a stroke)."""

        if state & (Gdk.ModifierType.CONTROL_MASK | Gdk.ModifierType.ALT_MASK | Gdk.ModifierType.SUPER_MASK):
            return False
        char = chr(Gdk.keyval_to_unicode(keyval) or 0)
        if not char.isprintable() or char.isspace() or not self._picker_takes_keys():
            return False
        self.show_section("search")
        box = self.search_view.start_typing()
        # A key emitted by code has no event to pass on, and a key the box did not take would be lost: its character
        # goes in as text instead.
        if controller.get_current_event() is None or not controller.forward(box):
            self.search_view.start_search(char)
        return True

    def _picker_takes_keys(self) -> bool:
        """The picker is the page on screen, with the focus in it, in the sidebar or nowhere: not in a text box, a dialog
        (the picker's warnings and the removal ask in one) or a popover (the sidebar's menu)."""

        if self.section != "suggest" or self.wizard is None or self.stack.get_visible_child() is not self.wizard:
            return False
        if self.split.get_collapsed() and not self.split.get_show_content():
            return False   # folded into one column, the window shows the sidebar as its page
        if self.get_visible_dialog() is not None:
            return False
        focus = self.get_focus()
        if focus is None:
            return True
        if isinstance(focus, Gtk.Editable) or focus.get_ancestor(Gtk.Popover) is not None:
            return False
        return any(focus is part or focus.is_ancestor(part) for part in (self.wizard, self.sidebar))

    def _on_picker_map(self, picker: Gtk.Widget) -> None:
        """The picker is on screen: once it is drawn and the crossfade to it has ended, Find apps is built behind it
        (_build_find_apps), so that its search box is ready before the first key. Built by that key, the box would be
        given the key at once, and an input method module (Fcitx, IBus) passes keys by until its own context, set up
        over D-Bus, is ready: Telex would miss the first keys."""

        if self.search_view is not None or self._find_apps_asked:
            return
        clock = picker.get_frame_clock()
        if clock is None:
            return
        self._find_apps_asked = True

        def drawn(_clock) -> None:
            if self.stack.get_transition_running():
                return   # built now, it would stall the crossfade
            clock.disconnect(handler)
            GLib.idle_add(self._build_find_apps)

        handler = clock.connect("after-paint", drawn)

    def _build_find_apps(self) -> bool:
        """Find apps built and added to the sections, not shown, with its search box realized: GTK 4.14 gives a text
        widget's input method the widget when the widget is realized, and the input method then makes its module's
        context, which gets ready while the person reads the picker. Nothing for a window closed or hidden meanwhile:
        the picker asks again when it shows."""

        self._find_apps_asked = False
        if not self.get_mapped():
            return False
        if self.search_view is None:
            self._built_section("search")
        self.search_view.entry.get_delegate().realize()
        return False

    def _refresh_flatpaks(self) -> None:
        def work() -> None:
            GLib.idle_add(done, installed_flatpaks())

        def done(found: set[str]) -> bool:
            self.flatpaks = found
            self._installed_changed()
            if self.search_view is not None:
                # Only this list: the catalog's installed apps are read after a job (_detect_after), so the job's apps
                # keep showing its end until then; Install would show for a moment.
                self.search_view.refresh_installed(flatpaks_only=True)
            return False

        threading.Thread(target=work, daemon=True).start()

    def _installed_page(self) -> Gtk.Widget:
        from .installed import InstalledView   # with the section, not with the window

        self.installed_view = InstalledView(self.inventory, self.jobs, on_open_entry=self.entries.open_entry,
                                            on_action=self.entries.action,
                                            on_search_site=self._search_for,
                                            on_open_system_updates=self._open_system_updates)
        self.installed_view.on_job_change(self.entries.row_running(self.jobs.state))
        self.installed_view.navigation.connect("popped", self._entry_page_closed)
        return self.installed_view

    # Installed: after a change made from it ---------------------------------------------------

    def _refresh_installed(self) -> None:
        """After a change made from Installed: which catalog apps are installed (the picker and Find apps show it), and
        the Flatpak apps."""

        from .common import background

        def done(result, error: Exception | None) -> None:
            if error is None:
                self.installed, self.twin_debs = result
                if self.search_view is not None:
                    self.search_view.refresh_installed()
                self._installed_changed()

        background(lambda: (installed_apps(self.catalog), self._read_twin_debs()), done)
        self._refresh_flatpaks()
        if self.unavailable:
            self._ask_apt()   # "Check for updates" reads apt's lists again

    def _open_system_updates(self) -> None:
        """View on the System parts row of Installed's "Updates available": the Updates page's System parts page."""

        self.show_section("updates")
        self.updates_view.open_system_page()

    def _updates_page(self) -> Gtk.Widget:
        from .. import rowmodel
        from .updates import UpdatesPage   # with the section, not with the window

        self.updates_view = UpdatesPage(self.inventory, self.jobs,
                                        on_open_tool=lambda tool: self._launch(rowmodel.tool_desktop_id(tool)),
                                        on_failure=self._updates_failed, on_changed=self._refresh_installed)
        # The first look at the updates, with the network (no password); until then the sidebar count is local.
        self.inventory.load(updates="network")
        return self.updates_view

    def _updates_failed(self, action: str, name: str, steps: list, result, when: datetime) -> None:
        """An update that did not work: the dialog of the entry page, with Ask for help (EntryActions._show_failure).
        The page's job is not an entry's, so a stand-in with the page's name takes the entry's place."""

        stand_in = SimpleNamespace(id="updates", name=name or _("Updates"))
        self.entries._show_failure(stand_in, action, steps, result, when)

    # Pages -----------------------------------------------------------------------------------

    def _set_page(self, name: str, widget: Gtk.Widget) -> None:
        old = self.stack.get_child_by_name(name)
        if old is not None:
            self.stack.remove(old)
        self.stack.add_named(widget, name)
        self.stack.set_visible_child_name(name)

    @staticmethod
    def _with_header(content: Gtk.Widget, title: str = "") -> Adw.ToolbarView:
        view = Adw.ToolbarView()
        header = Adw.HeaderBar()
        if title:
            header.set_title_widget(Adw.WindowTitle(title=title))
        view.add_top_bar(header)
        view.set_content(content)
        return view

    def _show_loading(self) -> None:
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=16, valign=Gtk.Align.CENTER)
        spinner = Gtk.Spinner(spinning=True, width_request=32, height_request=32)
        box.append(spinner)
        box.append(label(_("Checking installed apps…"), "dim-label", xalign=0.5))
        self._set_page("loading", self._with_header(box))

    def _detect_installed(self) -> None:
        def work() -> None:
            installed = installed_apps(self.catalog)
            self.twin_debs = self._read_twin_debs()
            GLib.idle_add(self._on_detected, installed)

        threading.Thread(target=work, daemon=True).start()
        self._ask_apt()

    def _ask_apt(self) -> None:
        """What cannot be installed on this computer, from apt's cache, in a thread (availability.ask). Not on CaramOS
        1.x, where every app can be."""

        if self._asking_apt or not availability.can_lack_apps():
            return
        self._asking_apt = True
        threading.Thread(target=lambda: GLib.idle_add(self._on_availability, availability.ask()), daemon=True).start()

    def _on_availability(self, found: Unavailable) -> bool:
        self._asking_apt = False
        if found != self.unavailable:
            self.unavailable = found
            if self.search_view is not None:
                self.search_view.refresh_available()
            if self.wizard is not None and self.stack.get_visible_child_name() == "wizard":
                self.show_wizard(selection=self.wizard.selection)
        waiting, self._waiting_for_apt = self._waiting_for_apt, None
        if waiting is not None:
            waiting()
        return False

    def _when_available(self, app: App, source_key: str, install: Callable[[], None]) -> None:
        """An Install button: install() once apt has said that this source of the app can be installed. One that cannot
        opens the app's page instead, which says why; no password is asked for."""

        if self._asking_apt:
            self._waiting_for_apt = lambda: self._when_available(app, source_key, install)
        elif (app.id, source_key) not in self.unavailable:
            install()
        else:
            self.show_section("search")
            self.search_view.open_catalog_app(app)

    def _on_detected(self, installed: set[str]) -> bool:
        self.installed = installed
        self.detected = True
        self._installed_changed()
        if self.pending_link is not None:
            link, self.pending_link = self.pending_link, None
            self.open_link(link)
        elif self.pending_windows_file is not None:
            path, self.pending_windows_file = self.pending_windows_file, None
            self.open_windows_file(path)
        elif self.pending_app_list is not None:
            path, self.pending_app_list = self.pending_app_list, None
            self.open_app_list(path)
        elif self.pending_package_file is not None:
            path, self.pending_package_file = self.pending_package_file, None
            self.open_package_file(path)
        elif self.section == "suggest":
            self.show_wizard()
        return False

    def flatpak_catalog_ids(self) -> set[str]:
        """The catalog apps that install from Flathub (an install of one puts a Flatpak app in place)."""

        return {app_id for app_id, app in self.catalog.apps.items() if app.method == "flatpak"}

    def _online(self) -> bool:
        return self.network.get_network_available() and \
            self.network.get_connectivity() in (Gio.NetworkConnectivity.FULL, Gio.NetworkConnectivity.LIMITED)

    def show_wizard(self, *, keep_choices: bool = False, selection: dict[str, set[str]] | None = None) -> None:
        if not self._online():
            self._show_offline()
            return
        if keep_choices and self.wizard is not None:
            self.stack.set_visible_child_name("wizard")
            return
        # A page built again with the same choices keeps the groups that were open.
        expanded = self.wizard.expanded_steps() if selection is not None and self.wizard is not None else None
        # An app installed from another of its sources (Chrome from Flathub) is installed too: never offered twice.
        self.wizard = WizardView(self.catalog, self.installed_any(), on_install=self._install_from_wizard,
                                 on_remove=self._remove_from_wizard, on_finish=self._finish_wizard,
                                 on_later=self.close if self.first_run else None, selection=selection,
                                 agreed=self.agreed, memory=self.picker_memory, on_find=self._find_apps,
                                 expanded=expanded,
                                 unavailable={app_id: why for (app_id, key), why in self.unavailable.items()
                                              if key == srcs.OWN})
        self.wizard.connect("map", self._on_picker_map)
        self._set_page("wizard", self.wizard)

    def _show_offline(self) -> None:
        if self.first_run:
            description = _("Connect to Wi-Fi or a network cable to download apps. CaramOS asks again at the next "
                            "login.")
        else:
            description = _("Connect to Wi-Fi or a network cable to download apps.")
        page = Adw.StatusPage(icon_name="network-offline-symbolic", title=_("No Internet connection"),
                              description=description)
        buttons = Gtk.Box(spacing=12, halign=Gtk.Align.CENTER)
        if self.first_run:   # elsewhere the sidebar goes to Installed; "Later" would close the whole App Center
            buttons.append(_pill(_("Later"), self.close))
        buttons.append(_pill(_("Try again"), self.show_wizard, suggested=True))
        page.set_child(buttons)
        self._set_page("offline", self._with_header(page))

        self._watch_network()

    def _watch_network(self) -> None:
        if not self._offline_watched:   # one handler for the window, not one for each time it is needed
            self._offline_watched = True
            self.network.connect("network-changed", self._on_network_changed)

    def _on_network_changed(self, *_args) -> None:
        if self._online() and self.stack.get_visible_child_name() == "offline":
            self.show_wizard()

    def _end_life(self, *_args) -> None:
        """The window goes for good (not hidden for a running job): queued API and icon work is dropped, so the process
        does not wait for it."""

        if self._apps_api_cached is not None:
            self._apps_api_cached.pool.shutdown(wait=False, cancel_futures=True)
        loader = getattr(self, "icon_loader", None)
        if loader is not None:
            loader.close()

    # Install flow ----------------------------------------------------------------------------

    def _busy(self) -> bool:
        """One job at a time (spec 7.9): while the helper works on a job, say so and do nothing."""

        if self.jobs.busy:
            self.toasts.add_toast(Adw.Toast(title=_("Wait until the current job is done"), timeout=6))
        return self.jobs.busy

    def _start_install(self, apps: list[App], action: str, after, helper_action: str = "",
                       helper_args: list[str] | None = None, groups: dict[str, list[str]] | None = None, *,
                       stay: bool = False) -> None:
        """helper_args and groups: for a batch (an app list), the helper's arguments and the ids that one run reports
        under a name of its own (InstallView). stay: the window stays on its section (Find apps shows the progress on
        the app) instead of moving to the install page of Suggestions."""

        if self._busy():
            return
        if self.result_toast is not None:   # what the job before came to: it no longer holds, or hides the next one
            self.result_toast.dismiss()
            self.result_toast = None

        def cancelled() -> None:
            self.jobs.release_external()
            self.install_view = None
            self.toasts.add_toast(Adw.Toast(title=_("Authentication was cancelled. Nothing was changed.")))
            if self.search_view is not None:
                self.search_view.refresh_installed()   # nothing changed: the tiles of Find apps drop the job's progress
            after(None)

        def done(results: Results) -> None:
            self.jobs.release_external()
            if self.install_view is not None:
                self.last_apps = list(apps)
                self.last_logs = {app_id: list(lines) for app_id, lines in self.install_view.logs.items()}
                for app in apps:   # kept for Report this app (app_logs.py)
                    if app.id in results:
                        app_logs.record((app.id,), {"remove": "remove", "update": "update"}.get(action, "install"),
                                        self.last_logs.get(app.id, []), ok=results[app.id][0])
                self.last_reasons = dict(self.install_view.reasons)
                self.last_codes = dict(self.install_view.codes)
                self.last_finished = datetime.now()
            self.install_view = None
            self._detect_after(results, after)

        self.running_action = action
        self.install_view = InstallView(apps, action=action, on_done=done, on_cancelled=cancelled,
                                        helper_action=helper_action, args=helper_args, groups=groups,
                                        on_progress=lambda percent: self.jobs.update_external(percent))
        self._set_page("install", self.install_view)
        if not stay:
            self.show_section("suggest")
        self.install_view.start()
        # The helper is taken until the page's run ends: the controller says so to the other sections.
        self.jobs.attach_external(self.install_view.title, app_ids=tuple(app.id for app in apps), action=action)

    def _detect_after(self, results: Results, after) -> None:
        def work() -> None:
            # Both lists before Find apps hears of it: a Flatpak list read later would show Install for a moment.
            installed = installed_apps(self.catalog)
            twin_debs = self._read_twin_debs()
            GLib.idle_add(finish, installed, installed_flatpaks(), twin_debs)

        def finish(installed: set[str], flatpaks: set[str], twin_debs: set[str]) -> bool:
            self.installed = installed
            self.flatpaks = flatpaks
            self.twin_debs = twin_debs
            self._installed_changed()
            if self.unavailable and not self.hidden_install:
                self._ask_apt()   # the run may have read newer lists
            if self.hidden_install:
                self._notify_and_quit(results)
            else:
                if self.search_view is not None:
                    self.search_view.refresh_installed()   # tiles of Find apps stop showing a job that ended
                after(results)
                if results is not None and self.scan_started:
                    self.inventory.load(updates="local")   # Installed, Updates and the count show what changed
                if self.pending_link is not None:
                    link, self.pending_link = self.pending_link, None
                    self.open_link(link)
                elif self.pending_windows_file is not None:
                    path, self.pending_windows_file = self.pending_windows_file, None
                    self.open_windows_file(path)
                elif self.pending_app_list is not None:
                    path, self.pending_app_list = self.pending_app_list, None
                    self.open_app_list(path)
                elif self.pending_package_file is not None:
                    path, self.pending_package_file = self.pending_package_file, None
                    self.open_package_file(path)
            return False

        threading.Thread(target=work, daemon=True).start()

    def _install_from_wizard(self, ids: list[str]) -> None:
        if self._asking_apt:
            self._waiting_for_apt = lambda: self._install_from_wizard(ids)
            return
        ids = [app_id for app_id in ids if (app_id, srcs.OWN) not in self.unavailable]
        if not ids:   # the picker, drawn again, says why
            return
        apps = [self.catalog.app(app_id) for app_id in ids]

        def after(results: Results | None) -> None:
            if results is None:
                # Authentication cancelled: back to the summary with the same choices.
                self.show_wizard(keep_choices=True)
            else:
                self._show_done(results)

        self._start_install(apps, "install", after)

    def _ask_then_install(self, app: App, install, declined=None) -> None:
        """An Install button: an app with a warning asks first (Cancel / Learn more / Install); install() runs when the
        user picks Install, or at once for any other app. declined(), when given, runs when the user does not."""

        def answered(yes: bool) -> None:
            if yes:
                self.agreed.add(app.id)
                install()
            elif declined is not None:
                declined()

        if app.warning is None or app.id in self.agreed:
            install()
        else:
            ask_before_install(self, app, answered)

    def _confirm_remove(self, app: App, remove) -> None:
        """Ask before removing an app; remove() runs when the user agrees."""

        if self._busy():   # not asked, and not remembered as removed (H-1253), while it could not run
            return
        from .dialogs import asked_removal, asking_removal

        if asking_removal(self):   # a double click on Remove: asked once
            return
        dialog = Adw.AlertDialog(heading=_("Remove %s?") % app.name,
                                 body=app.remove_note_text() or _("It is removed from this computer for every user. "
                                                                  "Your documents and other files stay."))
        dialog.add_response("cancel", _("Cancel"))
        dialog.add_response("remove", _("Remove"))
        dialog.set_response_appearance("remove", Adw.ResponseAppearance.DESTRUCTIVE)
        dialog.set_default_response("cancel")
        dialog.set_close_response("cancel")

        def answered(_dialog, response: str) -> None:
            if response == "remove":
                self._remember_removed(app)
                remove()

        dialog.connect("response", answered)
        asked_removal(self, dialog)
        dialog.present(self)

    def _remember_removed(self, app: App) -> None:
        """A suggested app the user removes is not ticked again in the picker, like one they unticked (H-1253)."""

        if app.id in suggested_ids(self.catalog):
            self.picker_memory.untick(app.id)

    def installed_any(self) -> set[str]:
        """The catalog apps installed from any of their sources: their own way (self.installed), their Flathub source
        (a system Flatpak) or their Ubuntu packages (sources.py). Nothing is read here: it runs on every picker draw."""

        found = set(self.installed)
        for app_id in self._twins():
            if app_id not in found and self._installed_twins(self.catalog.app(app_id)):
                found.add(app_id)
        return found

    def _twins(self) -> dict[str, list]:
        """The sources other than its own way of each catalog app that has some (the catalog does not change)."""

        if self._twins_cache is None:
            self._twins_cache = {app.id: srcs.sources_of(app)[1:] for app in self.catalog.apps.values()
                                 if len(srcs.sources_of(app)) > 1}
        return self._twins_cache

    def _read_twin_debs(self) -> set[str]:
        """In a worker: which packages of the catalog apps' Ubuntu sources are installed."""

        packages = [p for app in self.catalog.apps.values() if app.method != "apt" for p in app.ubuntu_packages]
        return detect.installed_debs(packages) if packages else set()

    def _installed_twins(self, app: App) -> list[srcs.Source]:
        """The sources of app other than its own way that are installed, by the lists read last."""

        return srcs.installed_sources(self._twins().get(app.id, []), installed_ids=set(), flatpaks=self.flatpaks,
                                      debs=self.twin_debs)

    def _remove_from_wizard(self, app: App) -> None:
        if app.id not in self.installed and (twins := self._installed_twins(app)):
            self._source_action(app, twins[0], "remove", None)   # installed from Flathub or Ubuntu's archive
            return

        def remove() -> None:
            selection = self.wizard.selection if self.wizard is not None else None

            def after(results: Results | None) -> None:
                self.show_wizard(selection=selection)
                if results is not None:
                    self._report_change(app, "remove", results)

            self._start_install([app], "remove", after)

        self._confirm_remove(app, remove)

    def _finish_wizard(self) -> None:
        if self.first_run:
            firstrun.mark_done()
        self.reopen_hint_shown = True
        self.close()

    def _show_done(self, results: Results) -> None:
        if self.first_run:
            firstrun.mark_done()
        failed = [self.catalog.app(app_id) for app_id, (ok, _error) in results.items() if not ok]
        done = len(results) - len(failed)
        content = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=24)
        buttons = Gtk.Box(spacing=12, halign=Gtk.Align.CENTER)
        if failed:
            if len(failed) == 1:
                title = _("%s was not installed") % failed[0].name
            else:
                title = ngettext("%d app was not installed", "%d apps were not installed", len(failed)) % len(failed)
            sentences = []
            if done:
                sentences.append(ngettext("%d other app is installed.", "%d other apps are installed.", done) % done)
            if problem.help_available():
                sentences.append(_("Try again now or later. If it still fails, press Ask for help to send VNLF what "
                                   "the installer logged."))
            else:
                sentences.append(_("Try again now or later. If it still fails, send the details below from "
                                   "Feedback & Help."))
            # The description is Pango markup: "&" in "Feedback & Help" would hide it.
            page = Adw.StatusPage(icon_name="dialog-warning-symbolic", title=title,
                                  description=GLib.markup_escape_text(" ".join(sentences)))
            content.append(clamp(self._failed_list(failed, results), 480))
            if problem.help_available():
                buttons.append(_pill(_("Ask for help"), lambda: self._ask_for_help("install", results)))
            buttons.append(_pill(_("Try again"), lambda: self._install_from_wizard([app.id for app in failed])))
        else:
            page = Adw.StatusPage(icon_name="emblem-ok-symbolic",
                                  title=ngettext("Installed %d app", "Installed %d apps", done) % done,
                                  description=ngettext("You can find it in the Start menu.",
                                                       "You can find them in the Start menu.", done))
            # Choose more apps: the picker again, with nothing ticked.
            buttons.append(_pill(_("Choose more apps"), lambda: self.show_wizard(selection={})))
        buttons.append(_pill(_("Close"), self.close, suggested=True))
        content.append(buttons)
        page.set_child(content)
        self._set_page("done", self._with_header(page))

    def _failed_list(self, apps: list[App], results: Results) -> Gtk.ListBox:
        """The apps that were not installed, with what to do when the App Center knows, and the installer's own
        words under Details."""

        listbox = boxed_list()
        for app in apps:
            row = Gtk.ListBoxRow(activatable=False)
            row.add_css_class("app-row")
            box = Gtk.Box(spacing=12)
            box.append(app_icon(app, 40))
            column = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2, valign=Gtk.Align.CENTER, hexpand=True)
            column.append(label(app.name, "row-title"))
            advice = results.get(app.id, (False, ""))[1]
            if advice and advice != self.last_reasons.get(app.id, advice):
                column.append(secondary(advice))
            box.append(column)
            report = Gtk.Button(label=_("Report"), valign=Gtk.Align.CENTER,
                                tooltip_text=_("Report to the CaramOS team"))
            report.add_css_class("flat")
            report.connect("clicked", lambda _button, a=app: self._report_failure(a, "install", results))
            box.append(report)
            row.set_child(box)
            listbox.append(row)
        reasons = "\n".join(f"{app.name}: {self.last_reasons.get(app.id) or results.get(app.id, (False, ''))[1]}"
                             for app in apps)
        details = Adw.ExpanderRow(title=_("Details"))
        text = label(reasons, "monospace", "details-text")
        text.set_selectable(True)
        inner = Gtk.ListBoxRow(activatable=False)
        inner.add_css_class("text-row")
        inner.set_child(text)
        details.add_row(inner)
        listbox.append(details)
        return listbox

    def _store_action(self, app: App, action: str) -> None:
        """Install or Remove of a catalog app outside the picker (Find apps): the window stays where it is and the app
        shows the progress; the picker is drawn again with what is installed now."""

        if action == "report":
            self.report_app(app_reports.subject_of_app(app))
            return
        if action == "open":
            self._launch(self.catalog_launcher(app), app_reports.subject_of_app(app))
            return

        def after(results: Results | None) -> None:
            self.show_wizard(selection=self.wizard.selection if self.wizard is not None else None)
            if results is not None:
                self._report_change(app, action, results)

        if action == "remove":
            self._confirm_remove(app, lambda: self._start_install([app], action, after, stay=True))
            return
        recommended = srcs.recommended(app)
        if not recommended.own:   # a tile's Install: the source its page recommends when nothing more is known
            self._source_action(app, recommended, "install", None)
            return
        self._when_available(app, srcs.OWN, lambda: self._ask_then_install(
            app, lambda: self._start_install([app], action, after, stay=True)))

    def _source_action(self, app: App, source: srcs.Source, action: str, old: srcs.Source | None) -> None:
        """Install, Open or Remove of one source of a catalog app (its page's "Where to install from"), or "switch":
        the app from the installed source old to source, asked first. The catalog's own way goes through
        _store_action; the Flathub source like an app of Flathub, the Ubuntu one like an app of Ubuntu's archive."""

        if action == "switch" and old is not None:
            self._when_available(app, source.key, lambda: self._confirm_switch(app, source, old))
            return
        if source.own:
            self._store_action(app, action)
            return
        twin = source.app
        if action == "open":
            from .search import twin_launcher

            self._launch(twin_launcher(twin), app_reports.subject_of_app(app))
            return

        def after(results: Results | None) -> None:
            self.show_wizard(selection=self.wizard.selection if self.wizard is not None else None)
            if results is not None:
                self._report_change(twin, action, results)

        run = self._source_runner(app, source, action, after)
        if action == "remove":
            self._confirm_remove(twin, run)
        else:
            self._when_available(app, source.key, run)

    def _source_runner(self, app: App, source: srcs.Source, action: str, after):
        """What starts the install or removal of one source, without asking: the catalog's way with its own steps,
        the Flathub source with flathub-install or flathub-remove, the Ubuntu one with pkg-install or pkg-remove."""

        if source.own:
            return lambda: self._start_install([app], action, after, stay=True)
        twin = source.app
        if source.key == srcs.FLATHUB_KEY:
            verb = "flathub-remove" if action == "remove" else "flathub-install"
            return lambda: self._start_install([twin], action, after, helper_action=verb, stay=True)
        verb = "pkg-remove" if action == "remove" else "pkg-install"
        return lambda: self._start_install([twin], action, after, helper_action=verb, helper_args=list(twin.targets),
                                           groups={"packages": [twin.id]}, stay=True)

    def _confirm_switch(self, app: App, new: srcs.Source, old: srcs.Source) -> None:
        """Ask, then install the app from new and, once that worked, remove the one from old (one app at a time: never
        two copies left half done). The settings of a Flatpak app live apart from the others'."""

        if self._busy():
            return
        from .source_choice import source_title

        names = {"app": app.name, "new": source_title(new), "old": source_title(old)}
        body = _("%(app)s is installed from %(new)s first, then the one from %(old)s is removed. Your documents stay. "
                 "The app's own settings may need to be set again.") % names
        dialog = Adw.AlertDialog(heading=_("Switch %(app)s to %(new)s?") % names, body=body)
        dialog.add_response("cancel", _("Cancel"))
        dialog.add_response("switch", _("Switch"))
        dialog.set_response_appearance("switch", Adw.ResponseAppearance.SUGGESTED)
        dialog.set_default_response("switch")
        dialog.set_close_response("cancel")

        def answered(_dialog, response: str) -> None:
            if response == "switch":
                self._switch_source(app, new, old)

        dialog.connect("response", answered)
        dialog.present(self)

    def _switch_source(self, app: App, new: srcs.Source, old: srcs.Source) -> None:
        """Install the app from new; once that worked, remove the one from old. A failed install leaves old as it was:
        the app is never left without a copy that works."""

        from .source_choice import source_title

        names = {"app": app.name, "new": source_title(new)}

        def removed(results: Results | None) -> None:
            self.show_wizard(selection=self.wizard.selection if self.wizard is not None else None)
            if results is None:
                return
            if results.get(old.app.id, (False, ""))[0]:
                self.toasts.add_toast(Adw.Toast(title=_("%(app)s now comes from %(new)s") % names, timeout=6))
            else:
                self._report_change(old.app, "remove", results)

        def installed(results: Results | None) -> None:
            if results is None or not results.get(new.app.id, (False, ""))[0]:
                self.show_wizard(selection=self.wizard.selection if self.wizard is not None else None)
                if results is not None:
                    self._report_change(new.app, "install", results)
                return
            self._remember_removed(old.app)
            self._source_runner(app, old, "remove", removed)()

        start = self._source_runner(app, new, "install", installed)
        if new.own:
            self._ask_then_install(app, start)
        else:
            start()

    def catalog_launcher(self, app: App) -> str:
        """The launcher that opens a catalog app, "" when none is known: the one the scan found for its Installed
        entry, else the first of the launchers its kind writes that is in the menu (app_launchers.py)."""

        inventory = self.inventory.inventory
        for entry in inventory.entries if inventory is not None else ():
            if entry.catalog_id == app.id and entry.launchers:
                return entry.launchers[0]
        for desktop_id in app_launchers.candidates(app, arch=app_launchers.dpkg_arch()):
            info = _desktop_app(desktop_id)
            if info is not None and info.should_show():
                return desktop_id
        return ""

    def _site_app_action(self, site, action: str) -> None:
        """Install, Open or Remove of an app of the VNLF apps site (Find apps). The catalog's own app of its Flathub id,
        or of its slug when it has none, goes through its own flow; any other installs from Flathub like an install
        link does. Report: Report this app about it."""

        if action == "report":
            self.report_app(app_reports.subject_of_site(site))
            return
        if site.apt_package:
            self._archive_app_action(site, action)
            return
        app = self.catalog.app_for_site(site.flatpak_id, site.slug, site.app_center_id)
        if app is not None:
            # The same app as one the catalog installs (maybe not from Flathub): never start its Flathub launcher.
            if action != "open":
                self._store_action(app, action)
            return
        if action == "open":
            self._launch(f"{site.flatpak_id}.desktop", app_reports.subject_of_site(site))
            return
        if action == "remove" and self.search_view.installed_elsewhere(site):
            # Not the Flatpak: its page in Installed removes what is there, with that page's checks. One click is
            # enough: up to 1.4.5 it only opened that page, where Remove had to be found and clicked again.
            launcher = f"{site.flatpak_id}.desktop"
            inventory = self.inventory.inventory
            entry = next((e for e in (inventory.entries if inventory else []) if launcher in e.launchers), None)
            if entry is not None:
                from ..rowmodel import possible_actions

                self._open_entry_page(entry)
                # What its page has no Remove for (locked, or files nobody installed) is not asked about either.
                if "remove" in possible_actions(entry, home=str(Path.home())):
                    self.entries.action(entry, "remove")
            else:   # not scanned yet, or not among the entries: the list, never a click without an answer
                self.show_section("installed")
            return
        flathub = flathub_app(site.flatpak_id, name=site.name, summary=site.short_desc, size_mb=1,
                              website=site.website_url)

        def after(results: Results | None) -> None:
            self.show_wizard(selection=self.wizard.selection if self.wizard is not None else None)
            if results is not None:
                self._report_change(flathub, action, results)

        if action == "remove":
            self._confirm_remove(flathub, lambda: self._start_install([flathub], "remove", after,
                                                                      helper_action="flathub-remove", stay=True))
        else:
            self._start_install([flathub], "install", after, helper_action="flathub-install", stay=True)

    def _archive_app_action(self, site, action: str) -> None:
        """Install, Open or Remove of an app of the Ubuntu archive (Find apps): one package, with the helper's
        pkg-install or pkg-remove, which check it again as root (helper_actions.validate_packages)."""

        if action == "open":
            self._launch(site.desktop_id, app_reports.subject_of_site(site))
            return
        app = apt_app(site.apt_package, name=site.name, summary=site.short_desc, website=site.website_url)

        def after(results: Results | None) -> None:
            self.show_wizard(selection=self.wizard.selection if self.wizard is not None else None)
            if results is not None:
                self._report_change(app, action, results)

        verb = "pkg-remove" if action == "remove" else "pkg-install"

        def run() -> None:
            self._start_install([app], action, after, helper_action=verb, helper_args=[app.id],
                                groups={"packages": [app.id]}, stay=True)

        if action == "remove":
            self._confirm_remove(app, run)
        else:
            run()

    def _report_change(self, app: App, action: str, results: Results) -> None:
        """How one app's install or removal went: a toast, or, when the removal was refused because other software
        needs the app (helper.py, code needed-by), a dialog with the whole reason and a Close button: a toast cuts
        long text off, and there is nothing to report to VNLF."""

        ok, reason = results.get(app.id, (False, ""))
        if ok or self.last_codes.get(app.id) != "needed-by":
            self.result_toast = self._result_toast(app, action, results)
            self.toasts.add_toast(self.result_toast)
            return
        dialog = Adw.AlertDialog(heading=_("%s was not removed") % app.name, body=reason)
        dialog.add_response("close", _("Close"))
        dialog.set_default_response("close")
        dialog.set_close_response("close")
        dialog.present(self)

    def _result_toast(self, app: App, action: str, results: Results) -> Adw.Toast:
        """A failure's toast has Report (Report to the CaramOS team): the report dialog, with Ask for help in it when
        Feedback & Help is on this computer (a toast has one button)."""

        toast = Adw.Toast(title=_change_text(app, action, results, self.last_codes.get(app.id, "")), timeout=6)
        if not results.get(app.id, (False, ""))[0]:
            toast.set_button_label(_("Report"))
            toast.set_timeout(0)   # the user may want the button: it stays until dismissed
            toast.connect("button-clicked", lambda _toast: self._report_failure(app, action, results))
        elif action == "install" and (launcher := self.catalog_launcher(app)):
            toast.set_button_label(_("Open"))
            # Round 2: the desktop's notification may be gone in seconds (Xfce's after 5 s), so when the user was
            # elsewhere this toast is the sure way to Open: it stays until dismissed or used. Seen as it came, it goes
            # (the page beneath has Open too).
            if not self.is_active():
                toast.set_timeout(0)
            toast.connect("button-clicked", lambda _toast: self._launch(launcher, app_reports.subject_of_app(app)))
        return toast

    def _report_failure(self, app: App, action: str, results: Results) -> None:
        """Report to the CaramOS team for an app the App Center could not install or remove: the kind chosen, the reason
        and the installer's lines of this run attached."""

        on_help = (lambda: self._ask_for_help(action, results)) if problem.help_available() else None
        self.report_app(app_reports.subject_of_app(app), kind="install",
                        action={"remove": "remove", "update": "update"}.get(action, "install"),
                        error=results.get(app.id, (False, ""))[1], lines=list(self.last_logs.get(app.id, [])),
                        on_help=on_help)

    def report_app(self, subject, **failure) -> None:
        """Report this app (ui/report.py) about subject (app_reports.Subject); failure: kind, action, error, lines,
        on_help of a failure."""

        self.reporter.open(self, subject, **failure)

    def _report_sent(self, _report) -> None:
        if self.requests_view is not None:
            self.requests_view.reports_changed()

    def _ask_for_help(self, action: str, results: Results, *, apps: list[App] | None = None,
                      logs: dict[str, list[str]] | None = None, when: datetime | None = None) -> None:
        """apps, logs and when: those of the failure; the last install or removal's when not given."""

        from ..rowmodel import SERVICE_VERBS

        apps = self.last_apps if apps is None else apps
        names = ", ".join(app.name for app in problem.failed(apps, results))
        if action in SERVICE_VERBS:
            message = _("The App Center could not change the service of %s.") % names
        elif action == "update-all":
            message = _("The App Center could not install some updates.")
        else:
            message = {"remove": _("The App Center could not remove %s."),
                       "update": _("The App Center could not update %s."),
                       "reinstall": _("The App Center could not reinstall %s."),
                       "logs": _("The App Center could not read the logs of %s.")}.get(
                action, _("The App Center could not install %s.")) % names
        if not problem.ask_for_help(action, apps, results, self.last_logs if logs is None else logs, message,
                                    self.last_finished if when is None else when):
            self.toasts.add_toast(Adw.Toast(title=_("Feedback & Help could not be opened."), timeout=6))

    # Install links ---------------------------------------------------------------------------

    def open_link(self, raw: str, back: str = "") -> None:
        """Show the page for an install link, as an app's page of Find apps: the app's card when the App Center
        suggests it, else what Flathub says about it. A link that comes while the apps are being checked or installed
        waits for that. back: the section its Back button opens ("requests": an answer of "Ask for an app"; "help": an app
        suggested for someone's request); a link
        that comes while the picker or a Windows file's page shows goes back there."""

        if not self.detected or (self.install_view is not None and self.install_view.running):
            if self.install_view is not None and self.install_view.running:
                self.toasts.add_toast(Adw.Toast(title=_("The link opens once the installation is done."), timeout=6))
            self.pending_link = raw
            return
        current = self.stack.get_visible_child_name() if self.section == "suggest" else ""
        if back:
            self.link_back = back
        elif current in ("wizard", "windows"):
            self.link_back = current
        else:
            self.link_back = ""   # back to Find apps
        self.link_token += 1
        self._show_link(raw)

    def _show_link(self, raw: str) -> None:
        try:
            link = links.parse_link(raw)
        except links.LinkError:
            self._show_link_status("invalid")
            return
        if link.catalog:
            # From the Start Menu: one of the catalog's apps, by its id.
            app = self.catalog.apps.get(link.app_id)
            if app is None:
                self._show_link_status("invalid")
            else:
                self._show_catalog_link(app)
            return
        app = self.catalog.app_for_flathub_id(link.app_id)
        if app is not None:
            self._show_catalog_link(app)
        else:
            self._fetch_flathub(link.app_id)

    def _link_back_action(self):
        """Where a link's page goes back to, when not to Find apps: the section or page the link came from."""

        if self.link_back in ("requests", "help"):
            section = self.link_back
            return lambda: self.show_section(section)
        if self.link_back == "wizard" and self.wizard is not None:
            return lambda: (self.show_section("suggest"), self.show_wizard(keep_choices=True))
        if self.link_back == "windows" and self.windows_state is not None:
            return lambda: (self.show_section("suggest"), self._back_to_windows())
        if self.link_back == "file" and self.file_look is not None:
            path = self.file_look.path
            return lambda: self.open_package_file(path)
        return None

    def _show_link_page(self, title: str, child: Gtk.Widget, *, show: bool = True) -> Adw.NavigationPage:
        """A link's page, on Find apps' pages: its header has the title and Back. show: Find apps opens (not when an
        answer from Flathub comes after the person went elsewhere)."""

        if show or self.search_view is None:
            self.show_section("search")
        page = Adw.NavigationPage(title=title, tag="detail", child=child)
        page.from_link = True
        self.search_view.show_page(page)
        return page

    def _link_page_closed(self, page: Adw.NavigationPage) -> None:
        """Back from a link's page: Find apps, or where the link came from."""

        back = self._link_back_action() if getattr(page, "from_link", False) else None
        self.link_back = ""
        if back is not None:
            back()

    def _link_later(self) -> None:
        """Later (or Back of a page that cannot show the app): back where the link came from, else to Find apps."""

        if self.search_view is not None:
            self.search_view.navigation.pop()

    def _show_catalog_link(self, app: App) -> None:
        installed = app.id in self.installed
        setup = flatpak_ops.flathub_state() if app.method == "flatpak" and not installed else flatpak_ops.READY
        self.show_section("search")
        page = self.search_view.open_catalog_app(app, note=setup_note(setup))
        page.from_link = True

    def _fetch_flathub(self, app_id: str, *, show: bool = True) -> None:
        token = self.link_token
        self._show_link_page("Flathub", loading_page(), show=show)

        def work() -> None:
            try:
                info = fetch_app(app_id)
            except FlathubError as exc:
                GLib.idle_add(self._show_flathub_error, token, app_id, exc.kind)
                return
            icon = fetch_icon(info, Path(GLib.get_user_cache_dir()) / "caramos-app-center" / "flathub-icons")
            self._check_flathub(token, info, str(icon) if icon else "")

        threading.Thread(target=work, daemon=True).start()

    def _check_flathub(self, token: int, info: FlathubApp, icon: str) -> None:
        """In a worker thread: what this computer has of the app, its runtime and Flathub; then the page."""

        installed = flatpak_app_installed(info.id)
        runtime_missing = bool(info.runtime) and not flatpak_runtime_installed(info.runtime)
        setup = flatpak_ops.flathub_state()
        GLib.idle_add(self._show_flathub_link, token, info, icon, installed, runtime_missing, setup)

    def _show_flathub_link(self, token: int, info: FlathubApp, icon: str, installed: bool, runtime_missing: bool,
                           setup: str) -> bool:
        if token != self.link_token:
            return False
        app = flathub_app(info.id, name=info.name, summary=info.summary, size_mb=round(info.installed_size / MB),
                          website=info.homepage, icon=icon)
        page = flathub_page(info, app, installed=installed, setup=setup, runtime_missing=runtime_missing,
                            elsewhere=not installed and own_launcher(info.id),
                            on_install=lambda app_: self._link_install(app_, info, icon),
                            on_remove=lambda app_: self._link_remove(app_, info, icon), on_later=self._link_later,
                            on_open=lambda: self._launch(f"{info.id}.desktop", app_reports.subject_of_app(app)),
                            on_report=lambda: self.report_app(app_reports.subject_of_app(app)))
        self._show_link_page(info.name, page, show=False)
        return False

    def _show_flathub_error(self, token: int, app_id: str, kind: str) -> bool:
        if token == self.link_token:
            if kind == "network" and not self._online():
                kind = "offline"
            self._show_link_status(kind, app_id, retry=lambda: self.open_link(links.PREFIX + app_id))
        return False

    def _show_link_status(self, kind: str, app_id: str = "", retry=None) -> None:
        if kind == "invalid":
            icon, title = "dialog-warning-symbolic", _("This link cannot be opened")
            text = _("The App Center opens only the app install links of %s.") % MORE_APPS_SITE
            retry = None
        elif kind == "not-found":
            icon, title = "system-search-symbolic", _("App not found")
            text = _("Flathub has no app %s.") % app_id
            retry = None
        elif kind == "offline":
            icon, title = "network-offline-symbolic", _("No Internet connection")
            text = _("Connect to Wi-Fi or a network cable, then try again.")
        else:
            icon, title = "dialog-warning-symbolic", _("Could not get the app's details")
            text = _("Flathub did not answer. Try again in a moment.")
        page = Adw.StatusPage(icon_name=icon, title=title, description=GLib.markup_escape_text(text))
        buttons = Gtk.Box(spacing=12, halign=Gtk.Align.CENTER)
        buttons.append(_pill(_("Back"), self._link_later, suggested=retry is None))
        if retry is not None:
            buttons.append(_pill(_("Try again"), retry, suggested=True))
        page.set_child(buttons)
        self._show_link_page(title, self._with_header(page), show=kind == "invalid")

    def _link_install(self, app: App, info: FlathubApp | None, icon: str = "") -> None:
        def after(results: Results | None) -> None:
            self._reopen_link(app, info, icon)
            if results is not None:
                self._report_change(app, "install", results)

        self._start_install([app], "install", after, helper_action="" if info is None else "flathub-install")

    def _link_remove(self, app: App, info: FlathubApp | None, icon: str = "") -> None:
        def remove() -> None:
            def after(results: Results | None) -> None:
                self._reopen_link(app, info, icon)
                if results is not None:
                    self._report_change(app, "remove", results)

            self._start_install([app], "remove", after, helper_action="" if info is None else "flathub-remove")

        self._confirm_remove(app, remove)

    def _reopen_link(self, app: App, info: FlathubApp | None, icon: str) -> None:
        """The link's page again after an install or removal, as it is now."""

        if info is None:
            self._show_catalog_link(app)
            return
        self.link_token += 1
        token = self.link_token
        self._show_link_page(info.name, loading_page())
        threading.Thread(target=self._check_flathub, args=(token, info, icon), daemon=True).start()

    # Windows files -------------------------------------------------------------------------------

    def open_windows_file(self, path: str) -> None:
        """Show the page of a Windows file: the apps that do its job on CaramOS, or asking the community. A file that
        comes while the apps are being checked or installed waits for that."""

        if not self.detected or (self.install_view is not None and self.install_view.running):
            if self.install_view is not None and self.install_view.running:
                self.toasts.add_toast(Adw.Toast(title=_("The file opens once the installation is done."), timeout=6))
            self.pending_windows_file = path
            return
        current = self.stack.get_visible_child_name()
        if current == "wizard":
            self.windows_back = current
        elif current != "windows":
            self.windows_back = ""
        self.windows_token += 1
        token = self.windows_token
        self._set_page("windows", windows_loading_page())
        self.show_section("suggest")
        threading.Thread(target=self._look_at_windows_file, args=(token, path), daemon=True).start()

    def _look_at_windows_file(self, token: int, path: str) -> None:
        """In a worker thread: what the file is, what the site's list says, the apps to show; then the page. With
        "always send" ticked, the file's names go to the site afterwards."""

        windows_file = windows_files.inspect_file(path)
        try:
            alternatives = windows_files.load_alternatives(data_dir() / "alternatives.json")
        except windows_files.ExportError:
            alternatives = None
        look = windows_files.look_at(windows_file, alternatives, windows_files.catalog_flatpak_ids(self.catalog),
                                     self.catalog.apps)
        choices = [] if look.vietnamese_input else self._choices_for(look)
        always = windows_files.always_send()
        GLib.idle_add(self._show_windows_page, token, look, choices, always, Asking())
        if always and look.installer:
            try:
                windows_files.send_report("opened", windows_file, look.software)
            except windows_files.ReportError:
                pass

    def _choices_for(self, look: windows_files.Look) -> list[Choice]:
        """In a worker thread: the suggestions as the page shows them, the catalog's apps by their cards, the other
        Flathub apps by what Flathub says (asked side by side); an app Flathub no longer has is left out."""

        flathub_ids = [item.flatpak_id for item in look.suggestions if not item.catalog_id][:MAX_FLATHUB_CHOICES]
        icons = Path(GLib.get_user_cache_dir()) / "caramos-app-center" / "flathub-icons"

        def ask(app_id: str):
            try:
                info = fetch_app(app_id)
            except FlathubError as exc:
                return None if exc.kind == "not-found" else (None, "")
            icon = fetch_icon(info, icons)
            return info, str(icon) if icon else ""

        with ThreadPoolExecutor(max_workers=4) as pool:
            answers = dict(zip(flathub_ids, pool.map(ask, flathub_ids)))
        installed_any = self.installed_any()
        choices = []
        for item in look.suggestions:
            if item.catalog_id:
                app = self.catalog.app(item.catalog_id)
                choices.append(Choice(item, app, installed=app.preinstalled or app.id in installed_any))
                continue
            if item.flatpak_id not in answers or answers[item.flatpak_id] is None:
                continue
            info, icon = answers[item.flatpak_id]
            if info is not None:
                app = flathub_app(info.id, name=info.name, summary=info.summary,
                                  size_mb=round(info.installed_size / MB), website=info.homepage, icon=icon)
            else:
                app = flathub_app(item.flatpak_id, name=item.name, summary="", size_mb=0)
            choices.append(self._flathub_choice(Choice(item, app, installed=False)))
        return choices

    @staticmethod
    def _flathub_choice(choice: Choice) -> Choice:
        """In a worker thread: whether a Flathub app is on this computer, from Flathub or as a .deb of the same name
        (File Roller is org.gnome.FileRoller either way), and the desktop file that opens it."""

        app_id = choice.suggestion.flatpak_id
        info = _desktop_app(f"{app_id}.desktop")
        launch_id = info.get_id() if info is not None and info.should_show() else ""
        installed = bool(launch_id) or flatpak_app_installed(app_id)
        return replace(choice, installed=installed, launch_id=launch_id if installed else "")

    def _show_windows_page(self, token: int, look: windows_files.Look, choices: list[Choice], always: bool,
                           asking: Asking) -> bool:
        if token != self.windows_token:
            return False
        self.windows_state = (look, choices, asking)
        self._render_windows(always)
        return False

    def _render_windows(self, always: bool | None = None) -> None:
        if self.windows_state is None:
            return
        look, choices, asking = self.windows_state
        back = None
        if self.windows_back == "wizard" and self.wizard is not None:
            back = lambda: self.show_wizard(keep_choices=True)  # noqa: E731
        page = windows_page(look, choices, always_send=windows_files.always_send() if always is None else always,
                            asking=asking, on_choice=self._windows_choice, on_launch=self._launch,
                            on_ask=self._windows_ask, on_always_send=self._set_always_send,
                            on_open=lambda url: open_uri(self, url), on_back=back)
        self._set_page("windows", page)

    def _windows_choice(self, choice: Choice) -> None:
        self.link_back = "windows"
        self.link_token += 1
        if choice.suggestion.catalog_id:
            self._show_catalog_link(choice.app)
        else:
            self._fetch_flathub(choice.app.id)

    def _back_to_windows(self) -> None:
        """The Windows file's page again, with what is installed now."""

        look, choices, asking = self.windows_state
        self.windows_token += 1
        token = self.windows_token
        self.stack.set_visible_child_name("windows")

        def work() -> None:
            installed_any = self.installed_any()
            now = [replace(choice, installed=choice.app.preinstalled or choice.app.id in installed_any)
                   if choice.suggestion.catalog_id else self._flathub_choice(choice) for choice in choices]
            GLib.idle_add(self._show_windows_page, token, look, now, windows_files.always_send(), asking)

        threading.Thread(target=work, daemon=True).start()

    def _launch(self, desktop_id: str, subject=None) -> None:
        """Open an app. What it prints goes to a file of app_logs (started again at each launch), so Report this app can
        say what it printed when it did not open. An app that stops with an error within seconds gets a quiet notice
        with Report (_watch_launch); subject: the app_reports.Subject to report, else one made of the launcher."""

        info = _desktop_app(desktop_id)
        launched = False
        pids: list[int] = []
        if info is not None:
            try:
                with app_logs.launch_output(desktop_id) as fd:
                    context = session_env.launch_context(Gio.AppLaunchContext())   # not the App Center's renderer
                    # The child is not reaped by GLib, so the watch below learns how it ended.
                    launched = info.launch_uris_as_manager_with_fds(
                        [], context, GLib.SpawnFlags.SEARCH_PATH | GLib.SpawnFlags.DO_NOT_REAP_CHILD, None, None,
                        lambda _info, pid, *_data: pids.append(pid), None, -1, fd, fd)
                for pid in pids:
                    self._watch_launch(pid, desktop_id, info.get_name() or desktop_id, subject)
            except OSError:   # no cache folder: opened as before, its output where the App Center's goes
                try:
                    launched = info.launch([], session_env.launch_context(Gio.AppLaunchContext()))
                except GLib.Error:
                    launched = False
            except GLib.Error:
                launched = False
        if not launched:
            self.toasts.add_toast(Adw.Toast(title=_("The app could not be opened."), timeout=6))

    def _watch_launch(self, pid: int, desktop_id: str, name: str, subject) -> None:
        """Owner check 13/12: an app that stops with an error within seconds of its launch (WordGrinder's window build)
        gets a notice with Report, which opens Report this app with what it printed. One that ends well (a launcher
        that hands over to a running copy exits 0) or runs longer gets none."""

        started = time.monotonic()
        self.launches_watched += 1

        def ended(pid_: int, status: int, *_data) -> None:
            GLib.spawn_close_pid(pid_)
            self.launches_watched -= 1
            error = app_logs.quick_failure(status, time.monotonic() - started, desktop_id)
            if not error:
                return
            about = subject or app_reports.Subject(app_reports.clean_app_id(desktop_id.removesuffix(".desktop")),
                                                   name, "launcher")
            about = replace(about, desktop_ids=tuple(dict.fromkeys((desktop_id, *about.desktop_ids))))
            toast = Adw.Toast(title=_("%s closed as soon as it opened.") % about.app_name, button_label=_("Report"),
                              timeout=10)
            toast.connect("button-clicked", lambda _toast: self.report_app(about, kind="broken", error=error))
            self.toasts.add_toast(toast)

        GLib.child_watch_add(GLib.PRIORITY_DEFAULT, pid, ended)

    def _windows_ask(self, use: str) -> None:
        if self.windows_state is None:
            return
        look, _choices, asking = self.windows_state
        asking.sending, asking.use = True, use
        self._render_windows()

        def work() -> None:
            try:
                answer = windows_files.send_report("asked", look.windows_file, look.software, use)
            except windows_files.ReportError as exc:
                GLib.idle_add(done, None, exc.kind)
                return
            GLib.idle_add(done, answer, "")

        def done(answer, kind: str) -> bool:
            asking.sending = False
            asking.answer = answer
            if self.windows_state is not None and self.windows_state[2] is asking:
                self._render_windows()
            if answer is None:
                if kind == "network":
                    text = _("Not sent: there is no Internet connection. Try again once the computer is online.")
                elif kind == "rate-limited":
                    text = _("The VNLF app site takes no more requests from this computer today. Try again tomorrow.")
                else:
                    text = _("The VNLF app site did not take the request. Try again later.")
                self.toasts.add_toast(Adw.Toast(title=text, timeout=8))
            return False

        threading.Thread(target=work, daemon=True).start()

    def _set_always_send(self, value: bool) -> None:
        try:
            windows_files.set_always_send(value)
        except OSError:
            self.toasts.add_toast(Adw.Toast(title=_("The setting could not be saved."), timeout=6))

    # Installer files ---------------------------------------------------------------------------------

    def open_package_file(self, path: str) -> None:
        """Show the page of an installer file (a .deb or an AppImage): what it is and what installing it would do here,
        on Find apps' pages. A file that comes while the apps are being checked or installed waits for that."""

        if not self.detected or (self.install_view is not None and self.install_view.running):
            if self.install_view is not None and self.install_view.running:
                self.toasts.add_toast(Adw.Toast(title=_("The file opens once the installation is done."), timeout=6))
            self.pending_package_file = path
            return
        self.file_token += 1
        token = self.file_token
        self.link_back = ""
        self._show_link_page(os.path.basename(path), file_loading_page())
        threading.Thread(target=self._look_at_file, args=(token, path), daemon=True).start()

    def _look_at_file(self, token: int, path: str) -> None:
        """In a worker thread: the file read, what installing it would do, the catalog's version; then the page."""

        try:
            if not os.path.isfile(path):
                raise local_files.FileError("missing", path)
            kind = local_files.kind_of(path)
            if kind == "deb":
                look = self._look_at_deb(path)
            elif kind == "appimage":
                look = self._look_at_appimage(path)
            else:
                raise local_files.FileError("unknown", path)
        except local_files.FileError as exc:
            GLib.idle_add(self._show_file_error, token, exc.kind, path)
            return
        except Exception:  # noqa: BLE001 - a file the readers choke on is a broken file to the person
            GLib.idle_add(self._show_file_error, token, "broken", path)
            return
        GLib.idle_add(self._show_file_page, token, look)

    @staticmethod
    def _file_icon(data: bytes, kind: str, sha256: str) -> str:
        """The file's own icon, kept in the cache for the page: its path, or "" without one."""

        if not data or kind not in ("png", "svg"):
            return ""
        folder = Path(GLib.get_user_cache_dir()) / "caramos-app-center" / "file-icons"
        try:
            folder.mkdir(parents=True, exist_ok=True)
            icon = folder / f"{sha256[:32]}.{kind}"
            if not icon.exists():
                icon.write_bytes(data)
        except OSError:
            return ""
        return str(icon) if kind == "svg" or picture_fits(str(icon)) else ""

    def _file_app(self, name: str, summary: str, icon: str, size: int, kind: str) -> App:
        """The file as an app of the install page and the toasts (the helper's events have the id "file")."""

        return App(id="file", name=name, category="", method="", targets=(), summary={"vi": summary, "en": summary},
                   pros={"vi": [], "en": []}, cons={"vi": [], "en": []}, size_mb=max(1, round(size / MB)), icon=icon,
                   icon_name="application-x-deb" if kind == "deb" and not icon else
                   "" if icon else "application-x-executable")

    def _twin_installed(self, twin: App | None) -> bool:
        return twin is not None and (twin.preinstalled or twin.id in self.installed)

    def _look_at_deb(self, path: str) -> FileLook:
        from ..protected import load_protected
        from ..helper_actions import upgrade_blocked

        deb = local_files.read_deb(path)
        plan = local_files.plan_deb(deb)
        try:
            blocked = upgrade_blocked(load_protected(data_dir() / "protected.json"), deb.package)
        except Exception:  # noqa: BLE001 - the helper checks again before it installs anything
            blocked = False
        twin = local_files.deb_twin(self.catalog, deb)
        launcher = ""
        if plan.relation == local_files.DEB_SAME:
            launcher = next((desktop_id for desktop_id in deb.launchers if _desktop_app(desktop_id) is not None), "")
        icon = self._file_icon(deb.icon_data, deb.icon_type, deb.sha256)
        app = self._file_app(deb.title, deb.comment or deb.summary, icon, deb.size, "deb")
        # The catalog's version counts as installed unless what is installed is this app from a file (the same package
        # name: the catalog's check cannot tell them apart).
        from_file = bool(plan.installed_version) and deb.package in _file_packages()
        return FileLook(path=path, app=app, deb=deb, plan=plan, relation=plan.relation, twin=twin,
                        twin_installed=self._twin_installed(twin) and not from_file, blocked=blocked,
                        launcher_id=launcher)

    def _look_at_appimage(self, path: str) -> FileLook:
        image = local_files.read_appimage(path)
        state = local_install.read_state(local_install.Placement(image.file_id))
        installed = str(state.get("version") or "") if state else ""
        if not state:
            relation = local_files.DEB_NEW
        elif state.get("sha256") == image.sha256:
            relation = local_files.DEB_SAME
        else:
            relation = local_files.relation_of(image.version or "0", installed or "0")
            if relation == local_files.DEB_SAME:   # another file of the same version: put this one in its place
                relation = local_files.DEB_UPGRADE
        fuse_missing = image.needs_fuse2 and not local_files.installed_version(local_install.FUSE2_PACKAGE)
        launcher = f"caramos-{image.file_id}.desktop" if state else ""
        twin = local_files.appimage_twin(self.catalog, image)
        icon = self._file_icon(image.icon_data, image.icon_type, image.sha256)
        app = self._file_app(image.name, image.comment, icon, image.size, "appimage")
        return FileLook(path=path, app=app, image=image, installed_version=installed, relation=relation, twin=twin,
                        twin_installed=self._twin_installed(twin), fuse_missing=fuse_missing,
                        launcher_id=launcher if launcher and _desktop_app(launcher) is not None else "")

    def _show_file_error(self, token: int, kind: str, path: str) -> bool:
        if token == self.file_token:
            page = file_error_page(kind, os.path.basename(path), self._link_later)
            self._show_link_page(os.path.basename(path), page, show=False)
        return False

    def _show_file_page(self, token: int, look: FileLook) -> bool:
        if token != self.file_token:
            return False
        self.file_look = look
        page = file_page(look, on_install=lambda: self._file_install(look), on_try=lambda: self._file_try(look),
                         on_twin=self._file_twin, on_open=lambda: self._launch(look.launcher_id),
                         on_remove=lambda: self._file_remove(look), on_later=self._link_later)
        shown = self._show_link_page(look.app.name, page, show=False)
        shown.file_path = look.path
        return False

    def refresh_file_page(self) -> None:
        """After a job of Installed (removing the app a .deb installed, from the file's page): that page, if it is
        open, says what the computer has now."""

        if self.search_view is None or self.section != "search":
            return
        path = getattr(self.search_view.navigation.get_visible_page(), "file_path", "")
        if path:
            self.open_package_file(path)

    def _file_twin(self, app: App) -> None:
        """The catalog's version of the file's app: its own page, whose Back comes to the file's page again."""

        self.link_back = "file"
        self.link_token += 1
        self._show_catalog_link(app)

    def _file_install(self, look: FileLook) -> None:
        if look.relation == local_files.DEB_DOWNGRADE:
            dialog = Adw.AlertDialog(heading=_("Go back to version %s?") % look.version,
                                     body=_("Version %s is installed. An older version may not read what the newer one "
                                            "saved, or may not work.") % (look.plan.installed_version if look.plan
                                                                         else look.installed_version))
            dialog.add_response("cancel", _("Cancel"))
            dialog.add_response("downgrade", _("Downgrade"))
            dialog.set_response_appearance("downgrade", Adw.ResponseAppearance.DESTRUCTIVE)
            dialog.set_default_response("cancel")
            dialog.set_close_response("cancel")
            dialog.connect("response", lambda _dialog, response: self._file_run_install(look)
                           if response == "downgrade" else None)
            dialog.present(self)
            return
        self._file_run_install(look)

    def _file_run_install(self, look: FileLook) -> None:
        if look.deb is not None:
            action, args = "deb-install", [look.path, look.deb.sha256, look.relation]
        else:
            action, args = "appimage-install", [look.path, look.image.sha256, look.image.file_id]

        def after(results: Results | None) -> None:
            self.open_package_file(look.path)
            if results is not None:
                self._report_change(look.app, "install", results)

        self._start_install([look.app], "install", after, helper_action=action, helper_args=args)

    def _file_remove(self, look: FileLook) -> None:
        """Remove, once installed: an AppImage through the helper's appimage-remove; a .deb as Installed removes it
        (what else would go is simulated and said first)."""

        if look.image is not None:
            def remove() -> None:
                def after(results: Results | None) -> None:
                    self.open_package_file(look.path)
                    if results is not None:
                        self._report_change(look.app, "remove", results)

                self._start_install([look.app], "remove", after, helper_action="appimage-remove",
                                    helper_args=[look.image.file_id])

            self._confirm_remove(look.app, remove)
            return
        inventory = self.inventory.inventory
        entry = next((e for e in inventory.entries if look.deb.package in e.packages), None) if inventory else None
        if entry is None:
            self.show_section("installed")
            self.toasts.add_toast(Adw.Toast(title=_("Find %s in the list to remove it.") % look.app.name, timeout=6))
            return
        self.entries.action(entry, "remove")

    def _file_try(self, look: FileLook) -> None:
        """Try it: the AppImage runs once from where it is, as the person; nothing is installed. The file gets its
        execute bit, as a file manager's "Allow executing" gives it; a file that cannot is copied into the cache first.
        Without FUSE 2 an older AppImage unpacks itself into /tmp instead (APPIMAGE_EXTRACT_AND_RUN)."""

        image = look.image
        program = image.path
        try:
            if not os.access(program, os.X_OK):
                os.chmod(program, os.stat(program).st_mode | 0o100)
        except OSError:
            try:
                folder = Path(GLib.get_user_cache_dir()) / "caramos-app-center" / "try"
                folder.mkdir(parents=True, exist_ok=True)
                for old in folder.iterdir():
                    old.unlink()
                copy = folder / image.file_name
                import shutil

                shutil.copyfile(program, copy)
                os.chmod(copy, 0o700)
                program = str(copy)
            except OSError:
                self.toasts.add_toast(Adw.Toast(title=_("The app could not be opened."), timeout=6))
                return
        launcher = Gio.SubprocessLauncher.new(Gio.SubprocessFlags.STDOUT_SILENCE | Gio.SubprocessFlags.STDERR_SILENCE)
        launcher.set_environ([f"{name}={value}" for name, value in session_env.environ().items()])
        if look.fuse_missing:
            launcher.setenv("APPIMAGE_EXTRACT_AND_RUN", "1", True)
        launcher.set_cwd(str(Path.home()))
        try:
            process = launcher.spawnv([program, *local_files.run_arguments(image)])
        except GLib.Error:
            self.toasts.add_toast(Adw.Toast(title=_("The app could not be opened."), timeout=6))
            return
        started = time.monotonic()
        self.toasts.add_toast(Adw.Toast(title=_("Opening %s…") % image.name, timeout=4))

        def ended(proc, result) -> None:
            try:
                proc.wait_finish(result)
            except GLib.Error:
                return
            if proc.get_if_exited() and proc.get_exit_status() != 0 and time.monotonic() - started < 15:
                self.toasts.add_toast(Adw.Toast(title=_("%s closed as soon as it opened.") % image.name, timeout=8))

        process.wait_async(None, ended)

    # App lists -------------------------------------------------------------------------------------

    def open_app_list(self, path: str) -> None:
        """Show what an app list file (.caramos-apps) would install here; asking for it is the menu's or a double click's."""

        self.app_lists.open(path)

    # Jobs and the scan ---------------------------------------------------------------------------

    def _on_job_change(self, state: JobState | None) -> None:
        if state is not None and not self.job_running:
            self.job_section = self.section
        self.job_running = state is not None
        self.sidebar.set_job(state)
        self.entries.on_job_change(state)
        if self.search_view is not None:
            self.search_view.on_job_change(state)
        if self.updates_view is not None:
            self.updates_view.on_job_change()
        if state is None and self.hidden_job:
            # After the job's own end, which the controller runs next.
            GLib.idle_add(self._finish_hidden_job)

    def _on_job_clicked(self) -> None:
        """The job bar: the page of the entry the job works on (spec 7.9); the install page of Suggestions for its own
        job, which shows each app's progress, even when it started from Find apps; else the section the job started
        from."""

        state, inventory = self.jobs.state, self.inventory.inventory
        if state is not None and not state.entry_ids and self.install_view is not None:
            self.show_section("suggest")
            return
        wanted = state.entry_ids[0] if state is not None and state.entry_ids else ""
        entry = next((e for e in inventory.entries if e.id == wanted), None) if wanted and inventory else None
        if entry is None:
            self.show_section(self.job_section)
            return
        self.show_section("system" if entry.tab is Tab.SYSTEM else "installed")
        self.entries.open_entry(entry)

    def _on_inventory(self) -> None:
        if self.inventory.updates is not None:
            from .. import updates   # loaded by the scan, not with the window (spec 7.11)

            self.sidebar.set_update_count(updates.updates_count(self.inventory.updates))
        self.entries.refresh_page()
        if self.search_view is not None:
            self.search_view.launchers_changed()   # an app installed a moment ago gets its Open button
        if self.startup_view is not None and self.inventory.inventory is not None:
            self.startup_view.refresh()   # the names and icons of Installed
        if self.history_view is not None:
            self.history_view.refresh()
        self.app_lists.on_inventory()
        self.app_lists.auto_back_up(self.account, on_saved=self._auto_backed_up)

    def _auto_backup_switched(self, on: bool) -> None:
        from .. import auto_backup

        if self.account.account is None:
            return
        auto_backup.switched(on, self.account.account)
        if on:
            self.app_lists.auto_back_up(self.account, on_saved=self._auto_backed_up)

    def _auto_backed_up(self) -> None:
        if self.lists_view is not None and self.section == "lists":
            self.lists_view.refresh()   # the automatic backup shows with its new time

    def _on_map(self, _window) -> None:
        if self.hidden_install or self.hidden_job:
            # Opened again before the job ended: it ends in the window, as if it had never been closed.
            self.hidden_install = self.hidden_job = False
            self.get_application().release()
        if not self.scan_started:
            self.scan_started = True
            GLib.timeout_add_seconds(2, self._start_scan)
        # Find apps' answers are not fetched here (owner 13/12: nothing ahead of time): Find apps asks when it opens,
        # with the answers of the disk cache first. Only the number of requests of others is (_count_help): one small
        # static file, at most every 6 hours.

    def _start_scan(self) -> bool:
        self.inventory.load()
        self._count_help()
        return False

    # Closing while installing ----------------------------------------------------------------

    def _on_close_request(self, _window) -> bool:
        installing = self.install_view is not None and self.install_view.running
        if installing or self.jobs.busy:
            # Keep working in the background; the application stays alive until it finishes and says how it went.
            if installing:
                self.hidden_install = True
            else:
                self.hidden_job = True
            self.get_application().hold()
            self.set_visible(False)
            return True
        if self.first_run and firstrun.closing_marks_done(self.stack.get_visible_child_name() or ""):
            firstrun.mark_done()
        # Only the autostarted picker explains where to find it again; a user who opened it knows.
        if self.first_run and not self.reopen_hint_shown and \
                self.stack.get_visible_child_name() in ("wizard", "offline"):
            self._show_reopen_hint()
            return True
        self._end_life()
        return False

    def _show_reopen_hint(self) -> None:
        """Closing the picker without installing: tell where to find the App Center again."""

        self.reopen_hint_shown = True
        dialog = Adw.AlertDialog(heading=_("Open the App Center again any time"),
                                 body=_("Double-click App Center on the Desktop, or look for “App Center” in the "
                                        "Start menu."))
        dialog.add_response("ok", _("Got it"))
        dialog.set_default_response("ok")
        dialog.set_close_response("ok")
        dialog.connect("response", lambda *_args: self.close())
        dialog.present(self)

    def _notify_and_quit(self, results: Results) -> None:
        if self.first_run:
            firstrun.mark_done()
        self.hidden_install = False
        application = self.get_application()
        failed = sum(1 for ok, _err in results.values() if not ok)
        notification = Gio.Notification.new(_("CaramOS App Center"))
        if self.running_action == "remove":
            app_id = next(iter(results))
            app = next((app for app in self.last_apps if app.id == app_id), None) or self.catalog.app(app_id)
            notification.set_body(_change_text(app, "remove", results))
        elif failed:
            notification.set_body(ngettext("%d app could not be installed.", "%d apps could not be installed.",
                                           failed) % failed)
        elif len(results) == 1 and (app := next((a for a in self.last_apps if a.id in results), None)) is not None \
                and (launcher := self.catalog_launcher(app)) and self._notify_with_open(app, results, launcher):
            notification = None   # one app: its notification has Open (notify_open.py)
        else:
            notification.set_body(_("Your apps are installed and ready in the menu."))
        if notification is not None:
            notification.set_icon(Gio.ThemedIcon.new("caramos-app-center"))
            application.send_notification("installed", notification)
        application.release()
        self.close()

    def _notify_with_open(self, app: App, results: Results, launcher: str) -> bool:
        """The notification that one app is installed, with Open (owner check 13/12). The App Center quits now, so a
        process of its own waits for the click (notify_open.py). Whether it started."""

        try:
            subprocess.Popen([sys.executable, "-m", "caramos_app_center.notify_open", _("CaramOS App Center"),
                              _change_text(app, "install", results), launcher],
                             start_new_session=True, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                             stderr=subprocess.DEVNULL, env=session_env.environ())   # it opens the app
        except OSError:
            return False
        return True

    def _finish_hidden_job(self) -> bool:
        if not self.hidden_job:   # shown again meanwhile
            return False
        if self.jobs.busy:
            # The job's end started another one: wait for that one; its end calls this again (_on_job_change).
            return False
        self.hidden_job = False
        # The window is hidden: the first-run hint about opening the App Center again cannot show.
        self.reopen_hint_shown = True
        application = self.get_application()
        if self.jobs.last_result is not None:   # work with nothing to report (a removal's check) says nothing
            notification = Gio.Notification.new(_("CaramOS App Center"))
            notification.set_body(finished_text(self.jobs.last_result))
            notification.set_icon(Gio.ThemedIcon.new("caramos-app-center"))
            application.send_notification("finished", notification)
        application.release()
        self.close()
        return False


def _change_text(app: App, action: str, results: Results, code: str = "") -> str:
    if results.get(app.id, (False, ""))[0]:
        return _("%s is installed") % app.name if action == "install" else _("%s was removed") % app.name
    # The reason is the installer's own last line, in English and often half-way ("trying again (3/5)"): it goes with
    # Report (the report dialog and its log), as on the done page's Details; the toast says it in plain words.
    if action == "install" and code == "network":
        return _("%s was not installed: no Internet. Try again once connected") % app.name
    if action == "install" and code == "disk-full":
        return _("%s was not installed: the disk is full. Free some space first") % app.name
    if action == "install":
        return _("%s was not installed") % app.name
    return _("Could not remove %s") % app.name


def _file_packages() -> set[str]:
    """The packages the App Center installed from .deb files (its history records)."""

    from ..history import read_records

    try:
        records = read_records()
    except OSError:
        return set()
    return {str(item) for record in records if record.get("action") == "deb-install" and record.get("ok") is True
            for item in (record.get("items") if isinstance(record.get("items"), list) else ())}


def _desktop_app(desktop_id: str) -> Gio.DesktopAppInfo | None:
    """The app of a desktop file id, or None (PyGObject raises TypeError where GIO returns NULL)."""

    try:
        return Gio.DesktopAppInfo.new(desktop_id)
    except TypeError:
        return None


def own_launcher(app_id: str) -> bool:
    """Whether a package of the system, not a Flatpak, has the menu entry <app_id>.desktop."""

    for info in Gio.AppInfo.get_all():
        if info.get_id() == f"{app_id}.desktop":
            return "/flatpak/exports/" not in (info.get_filename() or "")
    return False


def _pill(text: str, on_clicked, *, suggested: bool = False) -> Gtk.Button:
    """A button of a status page (the done and offline pages)."""

    button = Gtk.Button(label=text)
    button.add_css_class("pill")
    button.add_css_class("suggested-action" if suggested else "tinted")
    button.connect("clicked", lambda _button: on_clicked())
    return button
