"""Main window: a sidebar with four sections (shell.py) beside the open section (spec 7.1).

Suggestions holds the flow the App Center had before the sidebar, one page at a time (self.stack): loading,
offline, app picker, install (or remove) progress and done page, the pages an install link of the VNLF app site
opens (caramos-app://install/<Flathub app id>, links.py and linkpage.py), and the page a Windows installer opens
(windows_files.py and windowspage.py). Find apps, Installed and Updates are built the first time they open. One
helper job runs at a time (jobs.py), and the scan of the computer starts in the background 2 s after the window
shows (inventory_store.py).
"""

from __future__ import annotations

import os
import threading
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import datetime
from pathlib import Path

from gi.repository import Adw, Gio, GLib, Gtk

from ..i18n import _, ngettext

from .. import firstrun, flatpak_ops, links, problem, windows_files
from ..catalog import App, Catalog, data_dir, flathub_app
from ..detect import flatpak_app_installed, flatpak_runtime_installed, installed_apps, installed_flatpaks
from ..flathub import FlathubApp, FlathubError, fetch_app, fetch_icon
from ..picker_memory import PickerMemory, memory_file
from ..plan import suggested_ids
from .common import MORE_APPS_SITE, app_icon, boxed_list, clamp, label, open_uri, secondary
from .install import InstallView, Results
from .inventory_store import InventoryStore
from .jobs import JobController, JobResult, JobState, finished_text
from .linkpage import catalog_page, flathub_page, loading_page
from .shell import SECTIONS, Sidebar, about_dialog, section_title
from .warning import ask_before_install
from .windowspage import Asking, Choice, windows_loading_page, windows_page
from .wizard import WizardView

MB = 1000 * 1000
# The Flathub apps a Windows file's page shows at most (each one is a question to Flathub).
MAX_FLATHUB_CHOICES = 6
# What an entry's buttons do besides opening it and its services (rowmodel.entry_steps).
ENTRY_ACTIONS = ("update", "reinstall", "remove")
# The end of a failed job's output that its dialog shows under Details when the helper named no failed item.
FAILURE_LOG_LINES = 10


class MainWindow(Adw.ApplicationWindow):
    def __init__(self, application: Adw.Application, catalog: Catalog, *, page: str = "suggest", first_run: bool,
                 link: str | None = None, windows_file: str | None = None, app_list: str | None = None) -> None:
        super().__init__(application=application, title=_("CaramOS App Center"), default_width=1080,
                         default_height=760)
        self.set_size_request(360, 480)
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
        # Find apps, once opened, and the Flatpak apps on this computer (its rows say which are installed).
        self.search_view = None
        self.flatpaks: set[str] = set()
        # Installed, once opened.
        self.installed_view = None

        # Suggestions, one page at a time; the sections built so far, in the order they opened; the open one.
        self.stack = Gtk.Stack(transition_type=Gtk.StackTransitionType.CROSSFADE, transition_duration=220)
        self.section_pages: dict[str, Gtk.Widget] = {}
        self.section = ""
        self.sections = Gtk.Stack()
        self.content = Adw.NavigationPage(title=section_title("suggest"), child=self.sections)
        self.sidebar = Sidebar(on_section=self.show_section, on_job_clicked=self._on_job_clicked)
        self.split = Adw.NavigationSplitView(min_sidebar_width=220, max_sidebar_width=260, show_content=True)
        self.split.set_sidebar(Adw.NavigationPage(title=_("App Center"), child=self.sidebar))
        self.split.set_content(self.content)
        # Narrow windows fold into one column: the sidebar becomes the first page.
        narrow = Adw.Breakpoint.new(Adw.BreakpointCondition.parse("max-width: 640sp"))
        narrow.add_setter(self.split, "collapsed", True)
        self.add_breakpoint(narrow)
        self.toasts = Adw.ToastOverlay(child=self.split)
        self.set_content(self.toasts)

        self.jobs = JobController(self._on_job_change, application=application)
        # Whether a job is running, and the section it was started from (the job bar opens it).
        self.job_running = False
        self.job_section = "suggest"
        # The job an entry's button started: (entry id, action, unit); None for any other job.
        self.entry_job: tuple[str, str, str] | None = None
        self.inventory = InventoryStore()
        self.inventory.subscribe(self._on_inventory)
        self.scan_started = False

        about = Gio.SimpleAction.new("about", None)
        about.connect("activate", lambda *_args: about_dialog().present(self))
        self.add_action(about)
        # Exporting and importing app lists come with their pages; until then the menu items are dimmed.
        for name in ("export-list", "import-list"):
            action = Gio.SimpleAction.new(name, None)
            action.set_enabled(False)
            self.add_action(action)
        self.connect("close-request", self._on_close_request)
        self.connect("map", self._on_map)

        self.network = Gio.NetworkMonitor.get_default()
        self._show_loading()
        # The autostarted picker opens on the picker, whatever page was asked for.
        self.show_section("suggest" if first_run else page)
        self._detect_installed()

    # Sections --------------------------------------------------------------------------------

    def show_section(self, name: str) -> None:
        """Open a section of the sidebar; each one is built the first time it opens."""

        if name not in SECTIONS:
            raise ValueError(f"no section {name!r}")
        page = self.section_pages.get(name)
        fresh = page is None
        if page is None:
            page = self._section_page(name)
            self.section_pages[name] = page
            self.sections.add_named(page, name)
        self.section = name
        if name == "search" and self.search_view is not None and not fresh:
            self._refresh_flatpaks()   # what was installed meanwhile
        if name == "installed":
            self.installed_view.refresh()   # every time the section opens: the memory in use is measured then
        self.sections.set_visible_child(page)
        self.content.set_title(section_title(name))
        self.sidebar.select(name)
        self.split.set_show_content(True)
        if name == "suggest" and self.detected and self.stack.get_visible_child_name() == "loading":
            # The window opened on another section, so the picker was left for now.
            self.show_wizard()

    def _section_page(self, name: str) -> Gtk.Widget:
        if name == "suggest":
            return self.stack
        return {"search": self._search_page, "installed": self._installed_page, "updates": self._updates_page}[name]()

    def _search_page(self) -> Gtk.Widget:
        from .search import SearchView   # with the section, not with the window

        self.search_view = SearchView(self.catalog, self._apps_api(), installed=lambda: self.installed,
                                      installed_flatpaks=lambda: self.flatpaks, on_catalog_action=self._store_action,
                                      on_flathub=self._site_app_action)
        self._refresh_flatpaks()
        return self.search_view

    def _apps_api(self):
        from .. import updates
        from ..apps_api import ApiCache, AppsApi
        from ..i18n import ui_language

        return AppsApi(ApiCache(updates.cache_dir(Path.home(), os.environ) / "api"), lang=ui_language(),
                       version=problem._version())

    def _open_search(self, category: str) -> None:
        """A link of the picker to the VNLF apps site: Find apps, on that category ("" for the whole site)."""

        self.show_section("search")
        self.search_view.open_category(category)

    def _refresh_flatpaks(self) -> None:
        def work() -> None:
            GLib.idle_add(done, installed_flatpaks())

        def done(found: set[str]) -> bool:
            self.flatpaks = found
            if self.search_view is not None:
                self.search_view.refresh_installed()
            return False

        threading.Thread(target=work, daemon=True).start()

    def _installed_page(self) -> Gtk.Widget:
        from .installed import InstalledView   # with the section, not with the window

        self.installed_view = InstalledView(self.inventory, self.jobs, on_open_entry=self._open_entry,
                                            on_action=self._entry_action)
        self.installed_view.on_job_change(self._row_running(self.jobs.state))
        return self.installed_view

    # Installed: the entry page and what its buttons do ---------------------------------------------

    def _open_entry(self, entry) -> None:
        """A click on a row of Installed, or on the job bar: the entry's page, pushed on the section's own navigation
        (libadwaita gives it the back button)."""

        from .entry_detail import EntryDetailPage

        current = self._entry_page()
        if current is not None and current.entry.id == entry.id:
            return
        page = EntryDetailPage(entry, inventory=self.inventory.inventory,
                               on_action=lambda action: self._entry_action(page.entry, action),
                               on_service=lambda verb, unit, scope: self._entry_service(page.entry, verb, unit, scope),
                               on_autostart=self._entry_autostart,
                               on_logs=lambda unit, scope: self._entry_logs(page.entry, unit, scope))
        page.set_job(**self._page_job(entry))
        navigation = self.installed_view.navigation
        if current is not None:
            navigation.replace([self.installed_view.root_page, page])
        else:
            navigation.push(page)

    def _entry_page(self):
        """The entry page Installed shows, if any."""

        if self.installed_view is None:
            return None
        from .entry_detail import EntryDetailPage

        page = self.installed_view.navigation.get_visible_page()
        return page if isinstance(page, EntryDetailPage) else None

    def _refresh_entry_page(self) -> None:
        """After a scan, the open entry page shows its entry as it is now; an entry that is gone closes it."""

        page = self._entry_page()
        inventory = self.inventory.inventory
        if page is None or inventory is None or page.inventory is inventory:
            return
        entry = next((e for e in inventory.entries if e.id == page.entry.id), None)
        if entry is None:
            self.installed_view.navigation.pop()
        else:
            page.update(entry, inventory)

    def _entry_action(self, entry, action: str) -> None:
        """A button of an entry, on its row or its page: open it or its tool, or update, reinstall or remove it.
        Removing simulates first (spec 7.7)."""

        from .. import rowmodel

        if action == "open":
            if entry.launchers:
                self._launch(entry.launchers[0])
            return
        if action == "open-tool":
            self._launch(rowmodel.tool_desktop_id(entry.tool))
            return
        if self._busy():
            return
        method = self._method(entry)
        if action == "remove":
            self._check_removal(entry, method)
            return
        self._run_entry(entry, action, rowmodel.entry_steps(entry, action, apt_updates=self._apt_updates(), plan=None,
                                                            method=method))

    def _entry_service(self, entry, verb: str, unit: str, scope: str) -> None:
        """Start, stop, restart, enable or disable of a unit on the entry page: a quiet job (a spinner where it was
        asked, spec 7.9) of the helper, or of the person's own account for a unit of theirs."""

        from .. import rowmodel

        if self._busy():
            return
        self._run_entry(entry, verb, rowmodel.entry_steps(entry, verb, apt_updates={}, plan=None, unit=unit,
                                                          scope=scope), unit)

    def _catalog_app(self, entry) -> App | None:
        return self.catalog.apps.get(entry.catalog_id) if entry.catalog_id else None

    def _method(self, entry) -> str:
        """How the catalog installs the entry's app ("recipe", "apt", "flatpak", "web", "preinstalled"); "" for an
        entry the catalog does not have."""

        app = self._catalog_app(entry)
        return app.method if app is not None else ""

    def _apt_updates(self) -> dict:
        """The packages with a newer version, from the last scan's Updates data: those of the system part, and every
        package of an app row of apt."""

        from ..model import UpdateInfo

        view = self.inventory.updates
        if view is None:
            return {}
        found = {name: UpdateInfo(current, new, 0, "apt") for name, current, new in view.system}
        for entry, info in view.apps:
            if info.source == "apt":
                found.update(dict.fromkeys(entry.packages, info))
        return found

    def _check_removal(self, entry, method: str) -> None:
        """Remove: what it takes with it is simulated in a thread (the job controller is held meanwhile, so nothing
        else starts), then the person is asked in plain words, or told why it cannot be removed."""

        from ..protected import RemovalPlan
        from .common import background

        self.jobs.attach_external(_("Checking before removing %s…") % entry.name, entry_ids=(entry.id,))

        def done(plan, error: Exception | None) -> None:
            self.jobs.release_external()
            if error is not None or not isinstance(plan, RemovalPlan):
                plan = RemovalPlan(tuple(entry.packages), (), (), (), "simulation-failed")   # never removed blind
            if self.get_visible():
                self._confirm_entry_removal(entry, method, plan)

        background(lambda: self._removal_plan(entry, method), done)

    def _removal_plan(self, entry, method: str):
        """In a worker thread: what removing the entry takes with it (protected.plan_removal). An entry without
        packages (a Flatpak, an AppImage, a website) has nothing to simulate. The catalog's own removal of a recipe,
        Flatpak or website app leaves the orphans, so its plan names none; a lock still refuses it."""

        from .. import pkgdb, rowmodel
        from ..inventory import FAKE_ENV
        from ..protected import RemovalPlan, load_protected, lock_context, plan_removal

        if not entry.packages:
            return RemovalPlan((), (), (), (), "")
        if os.environ.get(FAKE_ENV):   # `make run`: the scan fixture's packages are not on this computer
            return RemovalPlan(entry.packages, entry.packages, (), (), "")
        packages = pkgdb.read_packages()
        rules = load_protected(data_dir() / "protected.json")
        # The helper's own rule (the session packages of every desktop), so a lock never shows only after the password.
        plan = plan_removal(list(entry.packages), packages, rules, lock_context(packages, rules, os.uname().release))
        return replace(plan, orphans=()) if method in rowmodel.CATALOG_REMOVALS else plan

    def _confirm_entry_removal(self, entry, method: str, plan) -> None:
        from .. import rowmodel
        from . import dialogs

        inventory = self.inventory.inventory
        entries = list(inventory.entries) if inventory is not None else [entry]
        # What a person knows the other software by: the dependents a removal would take are named so.
        names = {package: other.name for other in entries if other.id != entry.id for package in other.packages}
        states = {unit.name: unit.active for unit in inventory.units} if inventory is not None else {}
        page = self._entry_page()
        if page is not None and page.entry.id == entry.id:
            states.update(page.unit_states())
        text = rowmodel.removal_dialog(entry, plan, entries, names, unit_states=states)
        app = self._catalog_app(entry)
        note = app.remove_note_text() if app is not None else ""
        if text.allowed and note:
            text = replace(text, body=[*text.body, note])
        dialogs.confirm_removal(self, text, lambda: self._remove_entry(entry, method, plan))

    def _remove_entry(self, entry, method: str, plan) -> None:
        from .. import rowmodel

        if self._busy():
            return
        self._run_entry(entry, "remove", rowmodel.entry_steps(entry, "remove", apt_updates={}, plan=plan,
                                                              method=method))
        app = self._catalog_app(entry)
        if app is not None and self.jobs.busy:
            self._remember_removed(app)

    def _run_entry(self, entry, action: str, steps, unit: str = "") -> None:
        """An entry's action: its helper steps as one job, or an action of the person's own account."""

        from .. import rowmodel

        if isinstance(steps, str):
            self._run_user_action(entry, action, steps, unit)
            return
        if not steps:
            # Nothing left to do (the newer version came meanwhile, say): the next scan shows the entry as it is.
            self.toasts.add_toast(Adw.Toast(title=_("Nothing to do for %s.") % entry.name, timeout=6))
            self.inventory.load(ram=False, updates="local")
            return
        self.entry_job = (entry.id, action, unit)
        if not self.jobs.start(steps, title=self._entry_job_title(entry, action), entry_ids=(entry.id,),
                               on_done=lambda result: self._entry_done(entry, action, steps, result),
                               quiet=action in rowmodel.SERVICE_VERBS):
            self.entry_job = None

    def _run_user_action(self, entry, action: str, kind: str, unit: str) -> None:
        """An action of the person's own account, which needs no password and no helper (useractions.py): a Flatpak
        installed for this account, an AppImage in the home folder, a unit of the account. It holds the job controller
        like a helper job (one job at a time, spec 7.9), runs in a thread and ends like one."""

        from .. import useractions
        from .common import background

        home = Path.home()
        verb = {"update": "update", "reinstall": "reinstall", "remove": "uninstall"}.get(action, action)
        target = {"user-flatpak": entry.flatpak_id, "user-appimage": entry.appimage}.get(kind, unit)

        def work() -> bool:
            if kind == "user-flatpak":
                return useractions.flatpak_user(verb, entry.flatpak_id)
            if kind == "user-appimage":
                return useractions.remove_user_appimage(entry, home)
            return useractions.systemctl_user(action, unit)

        def done(ok, error: Exception | None) -> None:
            ok = error is None and bool(ok)
            logs = [] if ok else [f"{kind} {verb} {target}: {error or 'failed'}"]
            result = JobResult(ok, False, [] if ok else [entry.id], {}, logs)
            self.jobs.release_external(result)
            self._entry_done(entry, action, [(kind, [target])], result)

        self.entry_job = (entry.id, action, unit)
        self.jobs.attach_external(self._entry_job_title(entry, action), entry_ids=(entry.id,),
                                  quiet=kind == "user-service")
        background(work, done)

    @staticmethod
    def _entry_job_title(entry, action: str) -> str:
        """What the job bar says; a service's job is quiet (no bar), so its title is only the entry's name."""

        titles = {"update": _("Updating %s"), "reinstall": _("Reinstalling %s"), "remove": _("Removing %s")}
        return titles[action] % entry.name if action in titles else entry.name

    def _entry_done(self, entry, action: str, steps, result: JobResult) -> None:
        """An entry's job ended: a scan shows the computer as it is now, and a toast says it worked, or a dialog why it
        did not. The page of a service reads its state again by itself (EntryDetailPage.set_job)."""

        if not self.get_visible():
            return   # closed meanwhile: _finish_hidden_job says how it went
        self.inventory.load(ram=False, updates="local")
        if action in ENTRY_ACTIONS:
            self._refresh_installed()
        if result.cancelled:
            self.toasts.add_toast(Adw.Toast(title=_("Authentication was cancelled. Nothing was changed."), timeout=6))
        elif not result.ok:
            self._show_entry_failure(entry, action, steps, result, datetime.now())
        elif action in ENTRY_ACTIONS:
            done = {"update": _("Updated %s."), "reinstall": _("Reinstalled %s."), "remove": _("Removed %s.")}[action]
            self.toasts.add_toast(Adw.Toast(title=done % entry.name, timeout=6))

    def _refresh_installed(self) -> None:
        """After a change made from Installed: which catalog apps are installed (the picker and Find apps show it), and
        the Flatpak apps."""

        from .common import background

        def done(installed, error: Exception | None) -> None:
            if error is None:
                self.installed = installed
                if self.search_view is not None:
                    self.search_view.refresh_installed()

        background(lambda: installed_apps(self.catalog), done)
        self._refresh_flatpaks()

    def _show_entry_failure(self, entry, action: str, steps, result: JobResult, when: datetime) -> None:
        """Why an entry's job did not work: the helper's codes in plain words (problem.explained_text), its own English
        words under Details only, and Ask for help."""

        from . import dialogs

        headings = {"update": _("%s was not updated"), "reinstall": _("%s was not reinstalled"),
                    "remove": _("%s was not removed"), "start": _("%s did not start"), "stop": _("%s did not stop"),
                    "restart": _("%s did not restart"), "enable": _("%s does not start with the computer yet"),
                    "disable": _("%s still starts with the computer"), "logs": _("The logs of %s could not be read")}
        events = [result.events[item] for item in result.failed if item in result.events]
        sentences: list[str] = []
        for event in events:
            sentence = problem.explained_text(event)
            if sentence and sentence not in sentences:
                sentences.append(sentence)
        helped = problem.help_available()
        if not sentences:
            sentences.append(_("The App Center could not finish. Try again later. If it still fails, press Ask for "
                               "help to send VNLF what happened.") if helped else
                             _("The App Center could not finish. Try again later. If it still fails, send the details "
                               "below from Feedback & Help."))
        details = "\n".join(f"{event.get('id', '')}: {event.get('error') or event.get('code') or ''}"
                            for event in events) or "\n".join(result.logs[-FAILURE_LOG_LINES:])
        dialog = Adw.AlertDialog(heading=headings[action] % entry.name, body=" ".join(sentences))
        if details:
            dialog.set_extra_child(dialogs.details_list(details))
        if helped:
            dialog.add_response("help", _("Ask for help"))
        dialog.add_response("close", _("Close"))
        dialog.set_default_response("close")
        dialog.set_close_response("close")
        dialog.connect("response", lambda _dialog, response: self._ask_entry_help(entry, action, steps, result, when)
                       if response == "help" else None)
        dialog.present(self)

    def _ask_entry_help(self, entry, action: str, steps, result: JobResult, when: datetime) -> None:
        """Ask for help with an entry's failed job. problem.py speaks of apps: the entry stands in as one, with the
        helper steps as its method and targets."""

        app = App(id=entry.id, name=entry.name, category="", method=" ".join(verb for verb, _ids in steps),
                  targets=tuple(item for _verb, ids in steps for item in ids), summary={"vi": "", "en": ""},
                  pros={"vi": [], "en": []}, cons={"vi": [], "en": []}, size_mb=1)
        reasons = "; ".join(f"{item}: {result.events.get(item, {}).get('error') or result.codes.get(item) or ''}"
                            for item in result.failed) or "it did not finish"
        self._ask_for_help(action, {entry.id: (False, reasons)}, apps=[app], logs={entry.id: list(result.logs)},
                           when=when)

    def _entry_autostart(self, item, enabled: bool) -> None:
        """A start-at-login switch: this account's own file (no password), written in a thread; then a scan, so the
        list and the page show it."""

        from .. import useractions
        from .common import background

        home = Path.home()

        def done(_nothing, error: Exception | None) -> None:
            if error is not None:
                self.toasts.add_toast(Adw.Toast(title=_("The setting could not be saved."), timeout=6))
            if self.get_visible():
                self.inventory.load(ram=False, updates="local")

        background(lambda: useractions.toggle_autostart(item, enabled, home), done)

    def _entry_logs(self, entry, unit: str, scope: str) -> None:
        """View logs: the journal as this account can read it, in a thread; when it cannot, a system unit offers the
        administrator's view (spec 7.4)."""

        from .. import rowmodel, useractions
        from . import dialogs
        from .common import background

        def done(found, error: Exception | None) -> None:
            if not self.get_visible():
                return
            lines, readable = found if error is None else ([], False)
            admin = (lambda: self._admin_logs(entry, unit)) if not readable and scope == "system" else None
            dialogs.show_logs(self, rowmodel.logs_title(entry, unit), lines, on_as_admin=admin, readable=readable)

        background(lambda: useractions.read_journal(unit, scope), done)

    def _admin_logs(self, entry, unit: str) -> None:
        """View as administrator: the helper reads the journal (its service-log verb) in a quiet job; its lines come
        back as the job's logs."""

        from .. import rowmodel

        if self._busy():
            return
        self.jobs.start([("service-log", [unit])], title=rowmodel.logs_title(entry, unit), entry_ids=(entry.id,),
                        quiet=True, on_done=lambda result: self._admin_logs_done(entry, unit, result))

    def _admin_logs_done(self, entry, unit: str, result: JobResult) -> None:
        from .. import rowmodel
        from . import dialogs

        if not self.get_visible():
            return
        if result.cancelled:
            self.toasts.add_toast(Adw.Toast(title=_("Authentication was cancelled. Nothing was changed."), timeout=6))
        elif not result.ok:
            self._show_entry_failure(entry, "logs", [("service-log", [unit])], result, datetime.now())
        else:
            dialogs.show_logs(self, rowmodel.logs_title(entry, unit), list(result.logs), on_as_admin=None)

    def _row_running(self, state: JobState | None):
        """The entry a job updates, reinstalls or removes, the action and its percent (None when unknown), for its row
        on Installed; None for any other job."""

        job = self.entry_job
        if state is None or job is None or job[1] not in ENTRY_ACTIONS:
            return None
        return job[0], job[1], state.percent if state.steps else None

    def _page_job(self, entry) -> dict:
        """The job as the entry page shows it (EntryDetailPage.set_job)."""

        from .. import rowmodel

        state, job = self.jobs.state, self.entry_job
        mine = job if state is not None and job is not None and job[0] == entry.id else None
        running = None
        if mine is not None and mine[1] in ENTRY_ACTIONS:
            running = (mine[1], state.percent if state.steps else None)
        unit = mine[2] if mine is not None and mine[1] in rowmodel.SERVICE_VERBS else ""
        return {"busy": self.jobs.busy, "running": running, "unit": unit}

    def _updates_page(self) -> Gtk.Widget:
        return self._placeholder("updates")

    def _placeholder(self, name: str) -> Gtk.Widget:
        return self._with_header(Adw.StatusPage(title=section_title(name)))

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
            GLib.idle_add(self._on_detected, installed)

        threading.Thread(target=work, daemon=True).start()

    def _on_detected(self, installed: set[str]) -> bool:
        self.installed = installed
        self.detected = True
        if self.pending_link is not None:
            link, self.pending_link = self.pending_link, None
            self.open_link(link)
        elif self.pending_windows_file is not None:
            path, self.pending_windows_file = self.pending_windows_file, None
            self.open_windows_file(path)
        elif self.section == "suggest":
            self.show_wizard()
        return False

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
        self.wizard = WizardView(self.catalog, self.installed, on_install=self._install_from_wizard,
                                 on_remove=self._remove_from_wizard, on_finish=self._finish_wizard,
                                 on_later=self.close if self.first_run else None, selection=selection,
                                 agreed=self.agreed, memory=self.picker_memory, on_more=self._open_search)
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
        buttons.append(_pill(_("Later"), self.close))
        buttons.append(_pill(_("Try again"), self.show_wizard, suggested=True))
        page.set_child(buttons)
        self._set_page("offline", self._with_header(page))

        def on_changed(*_args) -> None:
            if self._online() and self.stack.get_visible_child_name() == "offline":
                self.show_wizard()

        self.network.connect("network-changed", on_changed)

    # Install flow ----------------------------------------------------------------------------

    def _busy(self) -> bool:
        """One job at a time (spec 7.9): while the helper works on a job, say so and do nothing."""

        if self.jobs.busy:
            self.toasts.add_toast(Adw.Toast(title=_("Wait until the current job is done"), timeout=6))
        return self.jobs.busy

    def _start_install(self, apps: list[App], action: str, after, helper_action: str = "") -> None:
        if self._busy():
            return

        def cancelled() -> None:
            self.jobs.release_external()
            self.install_view = None
            self.toasts.add_toast(Adw.Toast(title=_("Authentication was cancelled. Nothing was changed.")))
            after(None)

        def done(results: Results) -> None:
            self.jobs.release_external()
            if self.install_view is not None:
                self.last_apps = list(apps)
                self.last_logs = {app_id: list(lines) for app_id, lines in self.install_view.logs.items()}
                self.last_reasons = dict(self.install_view.reasons)
                self.last_codes = dict(self.install_view.codes)
                self.last_finished = datetime.now()
            self.install_view = None
            self._detect_after(results, after)

        self.running_action = action
        self.install_view = InstallView(apps, action=action, on_done=done, on_cancelled=cancelled,
                                        helper_action=helper_action)
        self._set_page("install", self.install_view)
        self.show_section("suggest")
        self.install_view.start()
        # The helper is taken until the page's run ends: the controller says so to the other sections.
        self.jobs.attach_external(self.install_view.title)

    def _detect_after(self, results: Results, after) -> None:
        def work() -> None:
            installed = installed_apps(self.catalog)
            GLib.idle_add(finish, installed)

        def finish(installed: set[str]) -> bool:
            self.installed = installed
            if self.hidden_install:
                self._notify_and_quit(results)
            else:
                after(results)
                if self.pending_link is not None:
                    link, self.pending_link = self.pending_link, None
                    self.open_link(link)
                elif self.pending_windows_file is not None:
                    path, self.pending_windows_file = self.pending_windows_file, None
                    self.open_windows_file(path)
            return False

        threading.Thread(target=work, daemon=True).start()

    def _install_from_wizard(self, ids: list[str]) -> None:
        apps = [self.catalog.app(app_id) for app_id in ids]

        def after(results: Results | None) -> None:
            if results is None:
                # Authentication cancelled: back to the summary with the same choices.
                self.show_wizard(keep_choices=True)
            else:
                self._show_done(results)

        self._start_install(apps, "install", after)

    def _ask_then_install(self, app: App, install) -> None:
        """An Install button: an app with a warning asks first (Cancel / Learn more / Install); install() runs when the
        user picks Install, or at once for any other app."""

        def answered(yes: bool) -> None:
            if yes:
                self.agreed.add(app.id)
                install()

        if app.warning is None or app.id in self.agreed:
            install()
        else:
            ask_before_install(self, app, answered)

    def _confirm_remove(self, app: App, remove) -> None:
        """Ask before removing an app; remove() runs when the user agrees."""

        if self._busy():   # not asked, and not remembered as removed (H-1253), while it could not run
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
        dialog.present(self)

    def _remember_removed(self, app: App) -> None:
        """A suggested app the user removes is not ticked again in the picker, like one they unticked (H-1253)."""

        if app.id in suggested_ids(self.catalog):
            self.picker_memory.untick(app.id)

    def _remove_from_wizard(self, app: App) -> None:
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
            # Nothing ticked: the recommended apps were ticked once, at the first run, and are not wanted again.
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
        """Install or Remove of a catalog app outside the picker (Find apps): the progress shows in Suggestions like
        any install, then the picker with what is installed now, and the section the action came from."""

        back = self.section

        def after(results: Results | None) -> None:
            self.show_wizard(selection=self.wizard.selection if self.wizard is not None else None)
            self.show_section(back)
            if results is not None:
                self._report_change(app, action, results)

        if action == "remove":
            self._confirm_remove(app, lambda: self._start_install([app], action, after))
        else:
            self._ask_then_install(app, lambda: self._start_install([app], action, after))

    def _site_app_action(self, site, action: str) -> None:
        """Install, Open or Remove of an app of the VNLF apps site that has a Flathub id (Find apps). The catalog's own
        app of that id goes through its own flow; any other installs from Flathub like an install link does."""

        app = self.catalog.app_for_flathub_id(site.flatpak_id)
        if app is not None:
            # The same app as one the catalog installs (maybe not from Flathub): never start its Flathub launcher.
            if action != "open":
                self._store_action(app, action)
            return
        if action == "open":
            self._launch(f"{site.flatpak_id}.desktop")
            return
        flathub = flathub_app(site.flatpak_id, name=site.name, summary=site.short_desc, size_mb=1,
                              website=site.website_url)
        back = self.section

        def after(results: Results | None) -> None:
            self.show_wizard(selection=self.wizard.selection if self.wizard is not None else None)
            self.show_section(back)
            self._refresh_flatpaks()
            if results is not None:
                self._report_change(flathub, action, results)

        if action == "remove":
            self._confirm_remove(flathub, lambda: self._start_install([flathub], "remove", after,
                                                                      helper_action="flathub-remove"))
        else:
            self._start_install([flathub], "install", after, helper_action="flathub-install")

    def _report_change(self, app: App, action: str, results: Results) -> None:
        """How one app's install or removal went: a toast, or, when the removal was refused because other software
        needs the app (helper.py, code needed-by), a dialog with the whole reason and a Close button: a toast cuts
        long text off, and there is nothing to report to VNLF."""

        ok, reason = results.get(app.id, (False, ""))
        if ok or self.last_codes.get(app.id) != "needed-by":
            self.toasts.add_toast(self._result_toast(app, action, results))
            return
        dialog = Adw.AlertDialog(heading=_("%s was not removed") % app.name, body=reason)
        dialog.add_response("close", _("Close"))
        dialog.set_default_response("close")
        dialog.set_close_response("close")
        dialog.present(self)

    def _result_toast(self, app: App, action: str, results: Results) -> Adw.Toast:
        toast = Adw.Toast(title=_change_text(app, action, results), timeout=6)
        if not results.get(app.id, (False, ""))[0] and problem.help_available():
            toast.set_button_label(_("Ask for help"))
            toast.set_timeout(0)   # the user may want the button: it stays until dismissed
            toast.connect("button-clicked", lambda _toast: self._ask_for_help(action, results))
        return toast

    def _ask_for_help(self, action: str, results: Results, *, apps: list[App] | None = None,
                      logs: dict[str, list[str]] | None = None, when: datetime | None = None) -> None:
        """apps, logs and when: those of the failure; the last install or removal's when not given."""

        from ..rowmodel import SERVICE_VERBS

        apps = self.last_apps if apps is None else apps
        names = ", ".join(app.name for app in problem.failed(apps, results))
        if action in SERVICE_VERBS:
            message = _("The App Center could not change the service of %s.") % names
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

    def open_link(self, raw: str) -> None:
        """Show the page for an install link: the app's card when the App Center suggests it, else what Flathub says
        about it. A link that comes while the apps are being checked or installed waits for that."""

        if not self.detected or (self.install_view is not None and self.install_view.running):
            if self.install_view is not None and self.install_view.running:
                self.toasts.add_toast(Adw.Toast(title=_("The link opens once the installation is done."), timeout=6))
            self.pending_link = raw
            return
        current = self.stack.get_visible_child_name()
        if current in ("wizard", "windows"):
            self.link_back = current
        self.link_token += 1
        self._show_link(raw)
        # After the link's page is in place: Suggestions shows it rather than making the picker first.
        self.show_section("suggest")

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
        if self.link_back == "wizard" and self.wizard is not None:
            return lambda: self.show_wizard(keep_choices=True)
        if self.link_back == "windows" and self.windows_state is not None:
            return self._back_to_windows
        return None

    def _link_later(self) -> None:
        back = self._link_back_action()
        if back is not None:
            back()
        else:
            self.close()

    def _show_catalog_link(self, app: App) -> None:
        setup = flatpak_ops.flathub_state() if app.method == "flatpak" else flatpak_ops.READY
        page = catalog_page(app, installed=app.id in self.installed, setup=setup,
                            on_install=lambda app_: self._ask_then_install(app_, lambda: self._link_install(app_, None)),
                            on_remove=lambda app_: self._link_remove(app_, None), on_back=self._link_back_action())
        self._set_page("link", page)

    def _fetch_flathub(self, app_id: str) -> None:
        token = self.link_token
        self._set_page("link", loading_page())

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
                            on_install=lambda app_: self._link_install(app_, info, icon),
                            on_remove=lambda app_: self._link_remove(app_, info, icon), on_later=self._link_later,
                            on_back=self._link_back_action())
        self._set_page("link", page)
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
        back = self._link_back_action()
        buttons.append(_pill(_("Back") if back is not None else _("Close"), back or self.close, suggested=retry is None))
        if retry is not None:
            buttons.append(_pill(_("Try again"), retry, suggested=True))
        page.set_child(buttons)
        self._set_page("link", self._with_header(page))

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
        self._set_page("link", loading_page())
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
        elif current not in ("windows", "link"):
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
        choices = []
        for item in look.suggestions:
            if item.catalog_id:
                app = self.catalog.app(item.catalog_id)
                choices.append(Choice(item, app, installed=app.preinstalled or app.id in self.installed))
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
            now = [replace(choice, installed=choice.app.preinstalled or choice.app.id in self.installed)
                   if choice.suggestion.catalog_id else self._flathub_choice(choice) for choice in choices]
            GLib.idle_add(self._show_windows_page, token, look, now, windows_files.always_send(), asking)

        threading.Thread(target=work, daemon=True).start()

    def _launch(self, desktop_id: str) -> None:
        info = _desktop_app(desktop_id)
        launched = False
        if info is not None:
            try:
                launched = info.launch([], None)
            except GLib.Error:
                launched = False
        if not launched:
            self.toasts.add_toast(Adw.Toast(title=_("The app could not be opened."), timeout=6))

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

    # Jobs and the scan ---------------------------------------------------------------------------

    def _on_job_change(self, state: JobState | None) -> None:
        if state is not None and not self.job_running:
            self.job_section = self.section
        self.job_running = state is not None
        if state is None:
            self.entry_job = None
        self.sidebar.set_job(state)
        if self.installed_view is not None:
            self.installed_view.on_job_change(self._row_running(state))
            page = self._entry_page()
            if page is not None:
                page.set_job(**self._page_job(page.entry))
        if state is None and self.hidden_job:
            # After the job's own end, which the controller runs next.
            GLib.idle_add(self._finish_hidden_job)

    def _on_job_clicked(self) -> None:
        """The job bar: the page of the entry the job works on (spec 7.9), else the section the job started from."""

        state, inventory = self.jobs.state, self.inventory.inventory
        wanted = state.entry_ids[0] if state is not None and state.entry_ids else ""
        entry = next((e for e in inventory.entries if e.id == wanted), None) if wanted and inventory else None
        if entry is None:
            self.show_section(self.job_section)
            return
        self.show_section("installed")
        self._open_entry(entry)

    def _on_inventory(self) -> None:
        if self.inventory.updates is not None:
            from .. import updates   # loaded by the scan, not with the window (spec 7.11)

            self.sidebar.set_update_count(updates.updates_count(self.inventory.updates))
        self._refresh_entry_page()

    def _on_map(self, _window) -> None:
        if self.hidden_install or self.hidden_job:
            # Opened again before the job ended: it ends in the window, as if it had never been closed.
            self.hidden_install = self.hidden_job = False
            self.get_application().release()
        if not self.scan_started:
            self.scan_started = True
            GLib.timeout_add_seconds(2, self._start_scan)

    def _start_scan(self) -> bool:
        self.inventory.load()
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
        else:
            notification.set_body(_("Your apps are installed and ready in the menu."))
        notification.set_icon(Gio.ThemedIcon.new("caramos-logo"))
        application.send_notification("installed", notification)
        application.release()
        self.close()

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
            notification.set_icon(Gio.ThemedIcon.new("caramos-logo"))
            application.send_notification("finished", notification)
        application.release()
        self.close()
        return False


def _change_text(app: App, action: str, results: Results) -> str:
    ok, error = results.get(app.id, (False, ""))
    if ok:
        return _("%s is installed") % app.name if action == "install" else _("%s was removed") % app.name
    values = {"app": app.name, "error": error or _("unknown error")}
    if action == "install":
        return _("Could not install %(app)s: %(error)s") % values
    return _("Could not remove %(app)s: %(error)s") % values


def _desktop_app(desktop_id: str) -> Gio.DesktopAppInfo | None:
    """The app of a desktop file id, or None (PyGObject raises TypeError where GIO returns NULL)."""

    try:
        return Gio.DesktopAppInfo.new(desktop_id)
    except TypeError:
        return None


def _pill(text: str, on_clicked, *, suggested: bool = False) -> Gtk.Button:
    """A button of a status page (the done and offline pages)."""

    button = Gtk.Button(label=text)
    button.add_css_class("pill")
    button.add_css_class("suggested-action" if suggested else "tinted")
    button.connect("clicked", lambda _button: on_clicked())
    return button
