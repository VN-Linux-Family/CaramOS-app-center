"""What the menu's "Export app list…" and "Install from a list…" do, and what double-clicking a .caramos-apps file does
(spec 7.10). The window owns one AppListActions; it gives the job controller, the scan, the catalog, the pages' stack,
the toasts and the install flow (_start_install, _ask_then_install).

A file is untrusted input: it is read with a size cap and parsed only by applist.parse_list; a file that does not parse
gets a status page and nothing more. Nothing is installed until the person presses the button and gives the password:
the one request is a "batch" (applist.import_step), so the password is asked once.
"""

from __future__ import annotations

import json
import os
from collections.abc import Callable
from dataclasses import dataclass, replace
from datetime import datetime

from gi.repository import Adw

from ..i18n import _, ngettext

from .. import account, applist, applist_flow, auto_backup, problem, rowmodel
from ..flathub import FlathubApp, fetch_app
from . import applist_page

PAGE = "applist"


def _toast(window, text: str) -> None:
    window.toasts.add_toast(Adw.Toast(title=text, timeout=6))


@dataclass(frozen=True)
class Backend:
    """What a list is checked with, all of it read-only: apt's simulation, what Flathub says about an app, and what apt
    would download. Tests and `make run` give stand-ins (fake_helper.py)."""

    simulate: Callable[[list[str]], dict[str, str]]
    flathub: Callable[[str], FlathubApp]
    apt_sizes: Callable[[list[str]], dict[str, int] | None]


def real_backend() -> Backend:
    return Backend(simulate=applist.simulate_install, flathub=fetch_app,
                   apt_sizes=applist_flow.apt_sizes)


def fake_backend() -> Backend:
    from .. import fake_helper

    return Backend(simulate=fake_helper.fake_simulate, flathub=fake_helper.fake_flathub,
                   apt_sizes=fake_helper.fake_apt_sizes)


class AppListActions:
    def __init__(self, window) -> None:
        """window: the MainWindow."""

        self.window = window
        # Each look at a file gets a number: only the newest one's answers are shown, and leaving the page ends them.
        self.token = 0
        # A list waiting for the first scan of the computer; an export waiting for it: "file" or "account".
        self.waiting: tuple[int, applist.AppList] | None = None
        self.exporting = ""
        self._to_account: tuple[object, Callable[[], None] | None] | None = None
        self.auto_running = False
        self.this_computer = False   # the list on the page is a backup the computer in use saved (open_text)
        self.page: applist_page.ImportPage | None = None

    @staticmethod
    def backend() -> Backend:
        return fake_backend() if os.environ.get("CARAMOS_APP_CENTER_FAKE_HELPER") == "1" else real_backend()

    # Export ----------------------------------------------------------------------------------

    def export(self) -> None:
        """Export app list…: the scan says what is installed, so a scan that has not finished is waited for."""

        self._export("file")

    def export_to_account(self, state, on_done: Callable[[], None] | None = None) -> None:
        """Back up to the account (owner 2026-12-12): the same list as the file, kept in the member's account on the apps
        site (state: ui/account.AccountState). on_done() once the site answered, to show the account's backups again."""

        self._to_account = (state, on_done)
        self._export("account")

    def _export(self, where: str) -> None:
        inventory = self.window.inventory
        if inventory.inventory is None:
            self.exporting = where
            if not inventory.loading:
                inventory.load()
            return
        self._export_now(where)

    def auto_back_up(self, state, on_saved: Callable[[], None] | None = None) -> None:
        """Back up automatically (auto_backup.py), after a scan of this computer: quietly, and only when the switch is
        on for the account signed in, the scan is done, and the apps are not the ones saved last time. state: the
        window's AccountState; on_saved() once the site kept it."""

        settings = auto_backup.load()
        inventory = self.window.inventory
        if (self.auto_running or not auto_backup.is_on(settings, state.account) or inventory.loading
                or inventory.inventory is None):
            return
        device = auto_backup.device_id()
        if not device:
            return
        from .common import background

        self.auto_running = True
        entries = list(inventory.inventory.entries)

        def made(result, error) -> None:
            if error is not None:
                self.auto_running = False
                return
            text, count = result
            content = json.loads(text)
            now = auto_backup.digest(content)
            if not auto_backup.has_apps(content) or now == settings.digest:
                self.auto_running = False
                return
            state.run(lambda signed_in: account.save_backup(signed_in, account.computer_name(), content,
                                                            app_count=count, device=device, auto=True,
                                                            http=state.http),
                      lambda _backup, failed: kept(now, failed))

        def kept(now: str, error) -> None:
            self.auto_running = False
            # Kept only if the switch is still on for the same account (is_on compares the email; the token may have
            # been traded meanwhile): it may have been turned off, or another account signed in.
            if error is None and auto_backup.is_on(auto_backup.load(), state.account):
                auto_backup.saved(auto_backup.load(), now)
                if on_saved is not None:
                    on_saved()

        background(lambda: applist_flow.export_document(entries, now=datetime.now().astimezone(),
                                                        environ=os.environ), made)

    def _export_now(self, where: str) -> None:
        entries = list(self.window.inventory.inventory.entries)
        if where == "file":
            applist_page.export_dialog(self.window, entries)
            return
        from .account import error_text
        from .common import background

        state, on_done = self._to_account
        window = self.window

        def finish() -> None:
            if on_done is not None:
                on_done()

        def made(result, error) -> None:
            if error is not None:
                _toast(window, _("The backup could not be made."))
                finish()
                return
            text, count = result
            content = json.loads(text)
            if not any(content.get(key) for key in ("catalog", "flathub", "apt")):
                _toast(window, _("Nothing to back up yet: no app was installed from the App Center, Flathub or the "
                                 "Ubuntu archive."))
                finish()
                return
            device = auto_backup.device_id()   # this computer knows its own backup in the list again
            state.run(lambda member: account.save_backup(member, account.computer_name(), content, app_count=count,
                                                         device=device, http=state.http),
                      lambda _backup, failed: saved(count, failed))

        def saved(count: int, error) -> None:
            if error is not None:
                _toast(window, error_text(error))
            else:
                state.confirmed()
                _toast(window, ngettext("Backed up %d app to your account.", "Backed up %d apps to your account.",
                                        count) % count)
            finish()

        background(lambda: applist_flow.export_document(entries, now=datetime.now().astimezone(),
                                                        environ=os.environ), made)

    def choose(self) -> None:
        """Install from a list…: ask for the file."""

        applist_page.ask_open_path(self.window, self.window.open_app_list)

    # A file ----------------------------------------------------------------------------------

    def open(self, path: str) -> None:
        """Show what the file would do here. A file that comes while the apps are being checked or installed waits."""

        window = self.window
        installing = window.install_view is not None and window.install_view.running
        if not window.detected or installing:
            if installing:
                _toast(window, _("The file opens once the installation is done."))
            window.pending_app_list = path
            return
        self._look(lambda: applist_flow.read_file(path))

    def open_text(self, text: str, this_computer: bool = False) -> None:
        """A backup from the account, as the text of a file: the same page as a file. Nothing waits for an install.
        this_computer: the computer in use saved it (account.Backup.device), and the page says so."""

        window = self.window
        if not window.detected or (window.install_view is not None and window.install_view.running):
            _toast(window, _("Open the backup again once the App Center has finished."))
            return
        self._look(lambda: applist.parse_list(text), this_computer=this_computer)

    def _look(self, read: Callable[[], applist.AppList], *, this_computer: bool = False) -> None:
        window = self.window
        self.this_computer = this_computer
        self.token += 1
        self.waiting = None
        token = self.token
        window._set_page(PAGE, applist_page.loading_page())
        window.show_suggest_as("lists")
        from .common import background

        background(read, lambda app_list, error: self._read(token, app_list, error))

    def back(self) -> None:
        """Leave the page: whatever is still being checked is dropped."""

        self.token += 1
        self.waiting = None
        self.window.show_wizard(keep_choices=True)
        self.window.show_section("lists")   # where the backup was opened, or where it belongs

    def _problem(self, kind: str) -> None:
        self.window._set_page(PAGE, applist_page.status_page(kind, on_back=self.back))

    def _read(self, token: int, app_list: applist.AppList | None, error: Exception | None) -> None:
        if token != self.token:
            return
        if error is not None:
            # A file that is not a list, and one that cannot be read: a plain sentence, never a traceback.
            self._problem("unreadable" if isinstance(error, OSError) else "invalid")
            return
        inventory = self.window.inventory
        if inventory.inventory is not None:
            self._plan(token, app_list)
            return
        self.waiting = (token, app_list)
        if not inventory.loading:
            inventory.load()

    def on_inventory(self) -> None:
        """The scan changed: go on with what waited for it."""

        window = self.window
        inventory = window.inventory
        if inventory.loading:
            return
        if self.exporting:
            where, self.exporting = self.exporting, ""
            if inventory.inventory is None:
                _toast(window, applist_flow.scan_failed_text())
            else:
                self._export_now(where)
        if self.waiting is not None:
            token, app_list = self.waiting
            self.waiting = None
            if token != self.token:
                return
            if inventory.inventory is None:
                self._problem("failed")
            else:
                self._plan(token, app_list)

    def _plan(self, token: int, app_list: applist.AppList) -> None:
        """What the list would do here: the simulations take up to two minutes, so in a worker thread."""

        from .common import background

        entries = list(self.window.inventory.inventory.entries)
        backend = self.backend()
        background(lambda: applist.plan_import(app_list, entries, self.window.catalog, simulate=backend.simulate),
                   lambda plan, error: self._planned(token, app_list, entries, backend, plan, error))

    def _planned(self, token: int, app_list: applist.AppList, entries, backend: Backend,
                 plan: applist.ImportPlan | None, error: Exception | None) -> None:
        if token != self.token:
            return
        if error is not None:
            self._problem("failed")
            return
        window = self.window
        names = applist_flow.present_names(plan, entries, window.catalog)
        self.page = applist_page.ImportPage(plan, app_list, window.catalog, names=names, on_install=self.install,
                                            on_cancel=self.back, this_computer=self.this_computer)
        window._set_page(PAGE, self.page)
        if plan.flathub or plan.apt:
            self._fetch_sizes(token, plan, backend, self.page)

    def _fetch_sizes(self, token: int, plan: applist.ImportPlan, backend: Backend, page) -> None:
        """Flathub's answers and apt's sizes, in the background: the page shows the total once it has them all."""

        from .common import background

        def work():
            flathub = applist_flow.fetch_flathub(plan.flathub, backend.flathub)
            return flathub, backend.apt_sizes(plan.apt) if plan.apt else {}

        def done(result, error: Exception | None) -> None:
            if token != self.token or self.page is not page:
                return
            flathub, apt = result if error is None else ({}, None)
            page.set_details(flathub, apt)

        background(work, done)

    # Installing ------------------------------------------------------------------------------

    def install(self, plan: applist.ImportPlan) -> None:
        """The button: first the apps with a warning are asked about, one after the other (an app the person declines
        leaves the list), then everything goes as one batch."""

        window = self.window
        if window._busy():
            return
        ids = list(plan.catalog)

        def ask(index: int, kept: list[str]) -> None:
            if index == len(ids):
                self._run(replace(plan, catalog=kept))
                return
            app = window.catalog.app(ids[index])
            window._ask_then_install(app, lambda: ask(index + 1, [*kept, app.id]),
                                     declined=lambda: ask(index + 1, kept))

        ask(0, [])

    def _run(self, plan: applist.ImportPlan) -> None:
        window = self.window
        action, args = applist.import_step(plan)
        if len(args) == 0:   # never an empty batch
            _toast(window, applist_flow.nothing_chosen_text())
            return
        names = dict(self.page.flathub_names) if self.page is not None else {}
        apps = applist_flow.install_apps(plan, window.catalog, names)

        def after(results) -> None:
            if results is None:   # the password was not given: back to the list, nothing changed
                window.stack.set_visible_child_name(PAGE)
                return
            # A Flatpak that was just installed: ask the remote again (rowmodel.updates_mode_after).
            # Only the items that worked count: a Flatpak that failed to install changed nothing.
            worked = [item for item in args if results.get(item.partition("=")[2], (False, ""))[0]]
            mode = rowmodel.updates_mode_after([(action, worked)], ok=bool(worked),
                                               flatpak_catalog_ids=window.flatpak_catalog_ids())
            window.inventory.load(ram=False, updates=mode)
            window._refresh_installed()
            self._show_done(results, apps, plan)

        window._start_install(apps, "install", after, helper_action=action, helper_args=args,
                              groups={"packages": plan.apt})
        window.show_suggest_as("lists")

    def _show_done(self, results, apps, plan: applist.ImportPlan) -> None:
        window = self.window
        failed_ids = {app_id for app_id, (ok, _error) in results.items() if not ok}
        failed = [app for app in apps if app.id in failed_ids]
        page = applist_page.done_page(
            len(results) - len(failed_ids), len(failed_ids),
            failed_list=window._failed_list(failed, results) if failed else None, on_close=window.close,
            on_retry=lambda: self._run(applist_flow.retry_plan(plan, failed_ids)), has_packages=bool(plan.apt),
            on_help=(lambda: window._ask_for_help("install", results)) if problem.help_available() else None)
        window._set_page("done", page)
