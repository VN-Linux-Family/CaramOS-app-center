"""What the buttons of Installed do (spec 7.4 to 7.9): an entry's page, Update, Reinstall and Remove, a unit's buttons
and switch, start-at-login switches and logs. The window owns one EntryActions; it opens the pages, starts the jobs
and shows the dialogs. What to do is decided without GTK: rowmodel.entry_steps and entry_removal_plan,
updates.upgrade_packages and problem.failure_dialog_text."""

from __future__ import annotations

import os
from dataclasses import replace
from datetime import datetime
from pathlib import Path

from gi.repository import Adw

from ..i18n import _

from .. import app_logs, app_reports, problem
from ..catalog import App, data_dir
from .jobs import JobResult, JobState

# What an entry's buttons do besides opening it and its services (rowmodel.entry_steps).
ENTRY_ACTIONS = ("update", "reinstall", "remove")
# What the entry's row and page show in place of the buttons: also the check before a removal (EntryActions._check_removal).
SHOWN_ACTIONS = (*ENTRY_ACTIONS, "check-removal")
# What failed, as a report says it (app_reports.ACTIONS): reinstalling is installing; Updates' "update-all" is updating.
REPORT_ACTIONS = {"update": "update", "reinstall": "install", "remove": "remove", "update-all": "update"}


class EntryActions:
    def __init__(self, window) -> None:
        """window: the MainWindow. It gives the job controller (jobs), the scan (inventory), the catalog, the Installed
        section (installed_view), the toasts, the parent of the dialogs, and _busy, _launch, _remember_removed,
        _refresh_installed and _ask_for_help."""

        self.window = window
        # The job an entry's button started: (entry id, action, unit); None for any other job.
        self.job: tuple[str, str, str] | None = None

    # The entry page ----------------------------------------------------------------------------

    def open_entry(self, entry) -> None:
        """A click on a row of Installed, or on the job bar: the entry's page, pushed on the section's own navigation
        (libadwaita gives it the back button)."""

        from .entry_detail import EntryDetailPage

        current = self.entry_page()
        if current is not None and current.entry.id == entry.id:
            return
        page = EntryDetailPage(entry, inventory=self.window.inventory.inventory,
                               on_action=lambda action: self.action(page.entry, action),
                               on_service=lambda verb, unit, scope: self.service(page.entry, verb, unit, scope),
                               on_autostart=self.autostart,
                               on_logs=lambda unit, scope: self.logs(page.entry, unit, scope))
        page.set_job(**self.page_job(entry))
        view = self.window.installed_view
        if current is not None:
            view.navigation.replace([view.root_page, page])
        else:
            view.navigation.push(page)

    def entry_page(self):
        """The entry page Installed shows, if any."""

        view = self.window.installed_view
        if view is None:
            return None
        from .entry_detail import EntryDetailPage

        page = view.navigation.get_visible_page()
        return page if isinstance(page, EntryDetailPage) else None

    def refresh_page(self) -> None:
        """After a scan, the open entry page shows its entry as it is now; an entry that is gone closes it."""

        page = self.entry_page()
        inventory = self.window.inventory.inventory
        if page is None or inventory is None or page.inventory is inventory:
            return
        entry = next((e for e in inventory.entries if e.id == page.entry.id), None)
        if entry is None:
            self.window.installed_view.navigation.pop()
        else:
            page.update(entry, inventory)

    # Buttons -------------------------------------------------------------------------------------

    def action(self, entry, action: str) -> None:
        """A button of an entry, on its row or its page: open it or its tool, or update, reinstall or remove it.
        Removing simulates first (spec 7.7)."""

        from .. import rowmodel, updates

        if action == "open":
            if entry.launchers:
                self.window._launch(entry.launchers[0], app_reports.subject_of_entry(entry))
            return
        if action == "open-tool":
            self.window._launch(rowmodel.tool_desktop_id(entry.tool))
            return
        if action == "report":   # Report this app (ui/report.py)
            self.window.report_app(app_reports.subject_of_entry(entry))
            return
        if self.window._busy():
            return
        method = self._method(entry)
        if action == "remove":
            self._check_removal(entry, method)
            return
        # Update sends only the packages of the entry's row that the helper upgrades.
        apt_updates = updates.upgrade_packages(self.window.inventory.updates)
        self._run(entry, action, rowmodel.entry_steps(entry, action, apt_updates=apt_updates, plan=None,
                                                      method=method))

    def service(self, entry, verb: str, unit: str, scope: str) -> None:
        """Start, stop, restart, enable or disable of a unit on the entry page: a quiet job (a spinner where it was
        asked, spec 7.9) of the helper, or of the person's own account for a unit of theirs."""

        from .. import rowmodel

        if self.window._busy():
            return
        self._run(entry, verb, rowmodel.entry_steps(entry, verb, apt_updates={}, plan=None, unit=unit, scope=scope),
                  unit)

    def autostart(self, item, enabled: bool) -> None:
        """A start-at-login switch: this account's own file (no password), written in a thread; then a scan, so the
        list and the page show it."""

        from .. import useractions
        from .common import background

        home = Path.home()

        def done(_nothing, error: Exception | None) -> None:
            if error is not None:
                self.window.toasts.add_toast(Adw.Toast(title=_("The setting could not be saved."), timeout=6))
            if self.window.get_visible():
                self.window.inventory.load(ram=False, updates="local")

        background(lambda: useractions.toggle_autostart(item, enabled, home), done)

    def logs(self, entry, unit: str, scope: str) -> None:
        """View logs: the journal as this account can read it, in a thread; when it cannot, a system unit offers the
        administrator's view (spec 7.4)."""

        from .. import rowmodel, useractions
        from . import dialogs
        from .common import background

        def done(found, error: Exception | None) -> None:
            if not self.window.get_visible():
                return
            lines, readable = found if error is None else ([], False)
            admin = (lambda: self._admin_logs(entry, unit)) if not readable and scope == "system" else None
            dialogs.show_logs(self.window, rowmodel.logs_title(entry, unit), lines, on_as_admin=admin,
                              readable=readable)

        background(lambda: useractions.read_journal(unit, scope), done)

    def _catalog_app(self, entry) -> App | None:
        return self.window.catalog.apps.get(entry.catalog_id) if entry.catalog_id else None

    def _method(self, entry) -> str:
        """How the catalog installs the entry's app ("recipe", "apt", "flatpak", "web", "preinstalled"); "" for an
        entry the catalog does not have, or one installed only from another of the app's sources
        (rowmodel.catalog_method)."""

        from .. import rowmodel

        return rowmodel.catalog_method(entry, self._catalog_app(entry))

    # Removal -------------------------------------------------------------------------------------

    def _check_removal(self, entry, method: str) -> None:
        """Remove: what it takes with it is simulated in a thread (the job controller is held meanwhile, so nothing
        else starts), then the person is asked in plain words, or told why it cannot be removed. It takes apt some
        seconds, so the entry's row and page say "Checking…" meanwhile: with grey buttons alone it looked as if
        nothing happened."""

        from ..protected import RemovalPlan
        from .common import background

        self.job = (entry.id, "check-removal", "")   # until the controller is released (on_job_change)
        self.window.jobs.attach_external(_("Checking before removing %s…") % entry.name, entry_ids=(entry.id,))

        def done(plan, error: Exception | None) -> None:
            self.window.jobs.release_external()
            if error is not None or not isinstance(plan, RemovalPlan):
                plan = RemovalPlan(tuple(entry.packages), (), (), (), "simulation-failed")   # never removed blind
            if self.window.get_visible():
                self._confirm_removal(entry, method, plan)

        background(lambda: self.removal_plan(entry, method), done)

    def removal_plan(self, entry, method: str):
        """In a worker thread: rowmodel.entry_removal_plan with this computer's kernel and the App Center's
        protected.json. `make run` asks for the fake plan, as the scan fixture's packages are not here: only with the
        fake helper (useractions.FAKE_ENV is "1", the test useractions makes), so a plan nothing simulated never
        reaches the real one."""

        from .. import rowmodel
        from ..useractions import FAKE_ENV

        return rowmodel.entry_removal_plan(entry, method, fake=os.environ.get(FAKE_ENV) == "1",
                                           rules_file=data_dir() / "protected.json",
                                           running_kernel=os.uname().release)

    def _confirm_removal(self, entry, method: str, plan) -> None:
        from .. import rowmodel, useractions
        from . import dialogs

        inventory = self.window.inventory.inventory
        entries = list(inventory.entries) if inventory is not None else [entry]
        # What a person knows the other software by: the dependents a removal would take are named by their entry.
        owners = rowmodel.package_owners(entry, entries)
        states = {unit.name: unit.active for unit in inventory.units} if inventory is not None else {}
        page = self.entry_page()
        if page is not None and page.entry.id == entry.id:
            states.update(page.unit_states())
        # An AppImage of the home folder goes with its launchers there (useractions.remove_user_appimage).
        steps = rowmodel.entry_steps(entry, "remove", apt_updates={}, plan=plan, method=method)
        launchers = useractions.appimage_launchers(entry, Path.home()) if steps == "user-appimage" else []
        text = rowmodel.removal_dialog(entry, plan, entries, owners, unit_states=states, launchers=launchers)
        app = self._catalog_app(entry)
        note = app.remove_note_text() if app is not None else ""
        if text.allowed and note:
            text = replace(text, body=[*text.body, note])
        dialogs.confirm_removal(self.window, text, lambda: self._remove(entry, method, plan))

    def _remove(self, entry, method: str, plan) -> None:
        from .. import rowmodel

        if self.window._busy():
            return
        self._run(entry, "remove", rowmodel.entry_steps(entry, "remove", apt_updates={}, plan=plan, method=method))
        app = self._catalog_app(entry)
        if app is not None and self.window.jobs.busy:
            self.window._remember_removed(app)

    # Jobs ----------------------------------------------------------------------------------------

    def _run(self, entry, action: str, steps, unit: str = "") -> None:
        """An entry's action: its helper steps as one job, or an action of the person's own account."""

        from .. import rowmodel

        if isinstance(steps, str):
            self._run_user_action(entry, action, steps, unit)
            return
        if not steps:
            # Nothing left to do (the newer version came meanwhile, say): the next scan shows the entry as it is.
            text = _("%s is already up to date.") if action == "update" else _("Nothing to do for %s.")
            self.window.toasts.add_toast(Adw.Toast(title=text % entry.name, timeout=6))
            self.window.inventory.load(ram=False, updates="local")
            return
        self.job = (entry.id, action, unit)
        if not self.window.jobs.start(steps, title=_job_title(entry, action), entry_ids=(entry.id,),
                                      on_done=lambda result: self._done(entry, action, steps, result),
                                      quiet=action in rowmodel.SERVICE_VERBS):
            self.job = None

    def _run_user_action(self, entry, action: str, kind: str, unit: str) -> None:
        """An action of the person's own account, which needs no password and no helper (useractions.py): a Flatpak
        installed for this account, an AppImage in the home folder, a unit of the account. It holds the job controller
        like a helper job (one job at a time, spec 7.9), runs in a thread and ends like one."""

        from .. import useractions

        home = Path.home()
        verb = {"update": "update", "reinstall": "reinstall", "remove": "uninstall"}.get(action, action)
        target = {"user-flatpak": entry.flatpak_id, "user-appimage": entry.appimage}.get(kind, unit)

        def work() -> bool:
            if kind == "user-flatpak":
                return useractions.flatpak_user(verb, entry.flatpak_id)
            if kind == "user-appimage":
                return useractions.remove_user_appimage(entry, home)
            return useractions.systemctl_user(action, unit)

        def make_result(ok, error: Exception | None) -> JobResult:
            ok = error is None and bool(ok)
            logs = [] if ok else [f"{kind} {verb} {target}: {error or 'failed'}"]
            return JobResult(ok, False, [] if ok else [entry.id], {}, logs)

        self.job = (entry.id, action, unit)
        run_external(self.window.jobs, _job_title(entry, action), (entry.id,), work, make_result,
                     lambda result: self._done(entry, action, [(kind, [target])], result), quiet=kind == "user-service")

    def _done(self, entry, action: str, steps, result: JobResult) -> None:
        """An entry's job ended: a scan shows the computer as it is now, and a toast says it worked, or a dialog why it
        did not. The page of a service reads its state again by itself (EntryDetailPage.set_job)."""

        from .. import rowmodel

        if action in ENTRY_ACTIONS and not result.cancelled:   # kept for Report this app (app_logs.py)
            app_logs.record(app_reports.subject_of_entry(entry).log_keys, REPORT_ACTIONS[action], result.logs,
                            ok=result.ok)
        if action == "update" and result.ok and not result.cancelled:
            self.window.inventory.drop_updates({entry.id})   # the row and the count go now; the scan says what is left
        if not self.window.get_visible():
            return   # closed meanwhile: the window's _finish_hidden_job says how it went
        # A Flatpak that was just updated must leave the Flatpak answer kept from the last check: ask the remote again.
        mode = rowmodel.updates_mode_after(steps, ok=result.ok and not result.cancelled, removal=action == "remove",
                                           flatpak_catalog_ids=self.window.flatpak_catalog_ids())
        self.window.inventory.load(ram=False, updates=mode)
        if action in ENTRY_ACTIONS:
            self.window._refresh_installed()
        if result.cancelled:
            self.window.toasts.add_toast(Adw.Toast(title=_("Authentication was cancelled. Nothing was changed."),
                                                   timeout=6))
        elif not result.ok:
            self._show_failure(entry, action, steps, result, datetime.now())
        elif action in ENTRY_ACTIONS:
            done = {"update": _("Updated %s."), "reinstall": _("Reinstalled %s."), "remove": _("Removed %s.")}[action]
            self.window.toasts.add_toast(Adw.Toast(title=done % entry.name, timeout=6))
            self.window.refresh_file_page()

    def _show_failure(self, entry, action: str, steps, result: JobResult, when: datetime) -> None:
        """Why an entry's job did not work (problem.failure_dialog_text): the helper's codes in plain words, its own
        English words under Details only, and Ask for help."""

        from . import dialogs

        helped = problem.help_available()
        text = problem.failure_dialog_text(action, entry.name, result, helped, offline=not self.window._online())
        dialog = Adw.AlertDialog(heading=text.heading, body=text.body)
        if text.details:
            dialog.set_extra_child(dialogs.details_list(text.details))
        reportable = action in REPORT_ACTIONS
        if reportable:
            dialog.add_response("report", _("Report to the CaramOS team"))
        if helped:
            dialog.add_response("help", _("Ask for help"))
        dialog.add_response("close", _("Close"))
        dialog.set_default_response("close")
        dialog.set_close_response("close")

        def answered(_dialog, response: str) -> None:
            if response == "help":
                self._ask_help(entry, action, steps, result, when)
            elif response == "report":
                self._report(entry, action, steps, result, when if helped else None)

        dialog.connect("response", answered)
        dialog.present(self.window)

    def _report(self, entry, action: str, steps, result: JobResult, when: datetime | None) -> None:
        """Report to the CaramOS team: the report dialog with the kind chosen and this job's log. when: Ask for help is
        there too (Feedback & Help is on this computer)."""

        reasons = "; ".join(f"{item}: {result.events.get(item, {}).get('error') or result.codes.get(item) or ''}"
                            for item in result.failed)
        if hasattr(entry, "packages"):
            subject = app_reports.subject_of_entry(entry)
        else:   # Updates' stand-in: the first thing that did not update names the report
            first = result.failed[0] if result.failed else entry.id
            subject = app_reports.Subject(app_reports.clean_app_id(first), entry.name, "updates", tuple(result.failed))
        on_help = (lambda: self._ask_help(entry, action, steps, result, when)) if when is not None else None
        self.window.report_app(subject, kind="install", action=REPORT_ACTIONS[action], error=reasons,
                               lines=list(result.logs), on_help=on_help)

    def _ask_help(self, entry, action: str, steps, result: JobResult, when: datetime) -> None:
        """Ask for help with an entry's failed job. problem.py speaks of apps: the entry stands in as one, with the
        helper steps as its method and targets."""

        app = App(id=entry.id, name=entry.name, category="", method=" ".join(verb for verb, _ids in steps),
                  targets=tuple(item for _verb, ids in steps for item in ids), summary={"vi": "", "en": ""},
                  pros={"vi": [], "en": []}, cons={"vi": [], "en": []}, size_mb=1)
        reasons = "; ".join(f"{item}: {result.events.get(item, {}).get('error') or result.codes.get(item) or ''}"
                            for item in result.failed) or "it did not finish"
        self.window._ask_for_help(action, {entry.id: (False, reasons)}, apps=[app],
                                  logs={entry.id: list(result.logs)}, when=when)

    def _admin_logs(self, entry, unit: str) -> None:
        """View as administrator: the helper reads the journal (its service-log verb) in a quiet job; its lines come
        back as the job's logs."""

        from .. import rowmodel

        if self.window._busy():
            return
        self.window.jobs.start([("service-log", [unit])], title=rowmodel.logs_title(entry, unit),
                               entry_ids=(entry.id,), quiet=True,
                               on_done=lambda result: self._admin_logs_done(entry, unit, result))

    def _admin_logs_done(self, entry, unit: str, result: JobResult) -> None:
        from .. import rowmodel
        from . import dialogs

        if not self.window.get_visible():
            return
        if result.cancelled:
            self.window.toasts.add_toast(Adw.Toast(title=_("Authentication was cancelled. Nothing was changed."),
                                                   timeout=6))
        elif not result.ok:
            self._show_failure(entry, "logs", [("service-log", [unit])], result, datetime.now())
        else:
            dialogs.show_logs(self.window, rowmodel.logs_title(entry, unit), list(result.logs), on_as_admin=None)

    # What Installed shows of the job --------------------------------------------------------------

    def on_job_change(self, state: JobState | None) -> None:
        """The job controller's state changed: the row and the page of the entry the job works on show it."""

        if state is None:
            self.job = None
        view = self.window.installed_view
        if view is None:
            return
        view.on_job_change(self.row_running(state))
        page = self.entry_page()
        if page is not None:
            page.set_job(**self.page_job(page.entry))

    def row_running(self, state: JobState | None):
        """The entry a job checks, updates, reinstalls or removes, the action and its percent (None when unknown), for its row
        on Installed; None for any other job."""

        job = self.job
        if state is None or job is None or job[1] not in SHOWN_ACTIONS:
            return None
        return job[0], job[1], state.percent if state.steps else None

    def page_job(self, entry) -> dict:
        """The job as the entry page shows it (EntryDetailPage.set_job)."""

        from .. import rowmodel

        state, job = self.window.jobs.state, self.job
        mine = job if state is not None and job is not None and job[0] == entry.id else None
        running = None
        if mine is not None and mine[1] in SHOWN_ACTIONS:
            running = (mine[1], state.percent if state.steps else None)
        unit = mine[2] if mine is not None and mine[1] in rowmodel.SERVICE_VERBS else ""
        return {"busy": self.window.jobs.busy, "running": running, "unit": unit}


def run_external(jobs, title: str, entry_ids: tuple[str, ...], work, make_result, finish, *,
                 quiet: bool = False) -> None:
    """Work of the person's own account (no password, no helper) as a job: it holds the controller like a helper job
    (one job at a time, spec 7.9), runs `work()` in a thread, then releases the controller with the JobResult
    `make_result(value, error)` makes (value: what work returned, error: what it raised, else None) and calls
    finish(result). The entry page and the Updates page both start their user-level actions here."""

    from .common import background

    def done(value, error: Exception | None) -> None:
        result = make_result(value, error)
        jobs.release_external(result)
        finish(result)

    jobs.attach_external(title, entry_ids=entry_ids, quiet=quiet)
    background(work, done)


def _job_title(entry, action: str) -> str:
    """What the job bar says; a service's job is quiet (no bar), so its title is only the entry's name."""

    titles = {"update": _("Updating %s"), "reinstall": _("Reinstalling %s"), "remove": _("Removing %s")}
    return titles[action] % entry.name if action in titles else entry.name
