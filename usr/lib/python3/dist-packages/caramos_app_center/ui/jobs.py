"""One helper job at a time (spec 7.9): its steps run one after the other through runner.HelperRun, and the window
hears its progress for the sidebar's job bar.

The helper takes one job at a time anyway (its lock file); the controller makes the window know it: start() says no
while a job runs, and the picker's install page, which runs its own helper (ui/install.py), takes the controller
with attach_external() for as long as it runs. While busy, the controller holds the application, so a job goes on
when its window is closed. No `gi` here: the window passes its application, and tests run without GTK.
"""

from __future__ import annotations

from collections import deque
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from typing import Any

from ..i18n import _

from .. import runner
from ..problem import MAX_LINES

# What apt prints while another program (Mint's Update Manager) holds the dpkg lock; the helper waits up to 600 s.
LOCK_LINES = ("Waiting for cache lock", "Could not get lock")
# What the helper prints while CaramOS' background system updates install (helper.SYSTEM_UPDATES_WAITING).
SYSTEM_UPDATES_LINE = "Waiting for CaramOS' background system updates"

Step = tuple[str, list[str]]


@dataclass(frozen=True)
class JobState:
    title: str
    percent: int
    message: str
    entry_ids: tuple[str, ...]
    step: int
    steps: int  # 0 for the picker's install page, which shows its own progress
    quiet: bool = False  # starting or stopping a service: a spinner where it was asked for, not the sidebar's bar
    # The apps the job installs or removes, and what it does to them ("install", "remove", "update" or ""): Find apps
    # shows the progress on those apps' rows and pages.
    app_ids: tuple[str, ...] = ()
    action: str = ""


@dataclass(frozen=True)
class JobResult:
    ok: bool
    cancelled: bool
    failed: list[str]  # the items the helper reported as failed
    codes: dict[str, str]  # failed item -> the helper's code, when it gave one
    logs: list[str]
    # failed item -> the helper's done event (its code, packages and English error), for the dialog's words
    events: dict[str, dict] = field(default_factory=dict)


def waiting_message(line: str) -> str:
    """The sentence for a helper line that says it is waiting for the dpkg lock, else ""."""

    if SYSTEM_UPDATES_LINE in line:
        return _("Waiting for CaramOS to finish installing system updates…")
    if any(text in line for text in LOCK_LINES):
        return _("Waiting for another program that is installing updates to finish…")
    return ""


def finished_text(result: JobResult) -> str:
    """How a job went, for the desktop notification when its window was closed meanwhile."""

    if result.cancelled:
        return _("Authentication was cancelled. Nothing was changed.")
    if result.ok:
        return _("The App Center has finished.")
    return _("Some of it could not be done. Open the App Center to see what.")


class _Job:
    def __init__(self, steps: list[Step], title: str, entry_ids: tuple[str, ...],
                 on_done: Callable[[JobResult], None], quiet: bool, app_ids: tuple[str, ...] = (),
                 action: str = "") -> None:
        self.steps = steps
        self.app_ids = app_ids
        self.action = action
        self.title = title
        self.entry_ids = entry_ids
        self.on_done = on_done
        self.quiet = quiet
        self.index = 0
        self.item = (1, 1)  # the helper's index and total of the item it works on
        self.reported = False  # whether the current step's helper reported any item
        self.token: object = object()  # the current step: callbacks of another step are ignored
        self.run: Any = None
        self.exit_failed = False
        self.cancelled = False
        self.failed: list[str] = []
        self.codes: dict[str, str] = {}
        self.events: dict[str, dict] = {}
        self.logs: deque[str] = deque(maxlen=MAX_LINES)


class JobController:
    """on_change gets the JobState at each change and None when the helper is free again."""

    def __init__(self, on_change: Callable[[JobState | None], None], run_factory=runner.HelperRun, *,
                 application=None) -> None:
        self.on_change = on_change
        self.run_factory = run_factory
        self.application = application
        self.last_result: JobResult | None = None
        self._job: _Job | None = None
        self._external = False
        self._state: JobState | None = None

    @property
    def busy(self) -> bool:
        return self._job is not None or self._external

    @property
    def state(self) -> JobState | None:
        return self._state

    def start(self, steps: list[Step], *, title: str, entry_ids: tuple[str, ...],
              on_done: Callable[[JobResult], None], quiet: bool = False, app_ids: tuple[str, ...] = (),
              action: str = "") -> bool:
        """Run the steps, (helper action, ids), one after the other; a failed step does not stop the rest. False, and
        nothing runs, while another job runs."""

        if self.busy:
            return False
        if not steps:
            raise ValueError("a job needs at least one step")
        self._job = _Job([(step, list(ids)) for step, ids in steps], title, tuple(entry_ids), on_done, quiet,
                        tuple(app_ids), action)
        self._hold()
        self._run_step(0)
        return True

    def attach_external(self, title: str, *, entry_ids: tuple[str, ...] = (), quiet: bool = False,
                        app_ids: tuple[str, ...] = (), action: str = "") -> None:
        """Work that is not a helper job of this controller holds it until release_external(): the picker's install
        page, which runs its own helper, and the entry page's actions of the person's own account (no password)."""

        if self.busy:
            raise RuntimeError("the helper is already running a job")
        self._external = True
        self.last_result = None
        self._hold()
        self._set_state(JobState(title, 0, "", tuple(entry_ids), 0, 0, quiet, tuple(app_ids), action))

    def update_external(self, percent: int, message: str = "") -> None:
        """The attached work's overall progress, 0 to 100: the sidebar draws a bar instead of the spinner."""

        if not self._external or self._state is None:
            return
        self._set_state(replace(self._state, percent=max(0, min(100, int(percent))), message=message, steps=1))

    def release_external(self, result: JobResult | None = None) -> None:
        """result: how the work went, kept as last_result (the window's notification when it was closed meanwhile);
        None for work with nothing to report."""

        if not self._external:
            return
        self._external = False
        self._state = None
        self.last_result = result
        self._release()
        self.on_change(None)

    # Steps -----------------------------------------------------------------------------------

    def _run_step(self, index: int) -> None:
        job = self._job
        job.index = index
        job.item = (1, 1)
        job.reported = False
        token = job.token = object()
        self._set_state(JobState(job.title, self._percent(job, 0.0), "", job.entry_ids, index + 1, len(job.steps),
                                 job.quiet, job.app_ids, job.action))
        action, ids = job.steps[index]
        try:
            run = self.run_factory(action, list(ids), lambda event: self._on_event(job, token, event),
                                   lambda code, cancelled: self._on_exit(job, token, code, cancelled))
        except Exception as error:  # noqa: BLE001 - a helper that cannot start fails its step, the job goes on
            job.logs.append(f"{action}: {error}")
            self._on_exit(job, token, 1, False)
            return
        if job.token is token:  # still this step: the run did not end before returning
            job.run = run

    def _on_event(self, job: _Job, token: object, event: dict[str, Any]) -> None:
        if job is not self._job or token is not job.token:
            return
        kind = event.get("event")
        if kind == "log":
            line = str(event.get("line", ""))
            job.logs.append(line)
            waiting = waiting_message(line)
            if waiting:
                self._set_state(replace(self._state, message=waiting))
        elif kind == "start":
            try:
                total = max(1, int(event.get("total", 1)))
                job.item = (min(max(1, int(event.get("index", 1))), total), total)
            except (TypeError, ValueError):
                job.item = (1, 1)
            self._progress(job, 0)
        elif kind == "progress":
            self._progress(job, int(event.get("percent", 0)))
        elif kind == "done":
            job.reported = True
            if not event.get("ok"):
                item = str(event.get("id", ""))
                job.failed.append(item)
                job.events[item] = dict(event)
                if event.get("code"):
                    job.codes[item] = str(event["code"])

    def _progress(self, job: _Job, percent: int) -> None:
        index, total = job.item
        fraction = ((index - 1) + max(0, min(100, percent)) / 100) / total
        # A progress event means the helper works again: no more waiting for the lock.
        self._set_state(replace(self._state, percent=self._percent(job, fraction), message=""))

    def _on_exit(self, job: _Job, token: object, code: int, cancelled: bool) -> None:
        if job is not self._job or token is not job.token:
            return
        job.run = None
        job.token = object()
        if cancelled and not job.reported:
            # The password was not given: the next steps would only ask again.
            job.cancelled = True
            self._finish(job)
            return
        if code != 0:
            job.exit_failed = True
        if job.index + 1 < len(job.steps):
            self._run_step(job.index + 1)
        else:
            self._finish(job)

    def _finish(self, job: _Job) -> None:
        ok = not (job.cancelled or job.failed or job.exit_failed)
        result = JobResult(ok, job.cancelled, list(job.failed), dict(job.codes), list(job.logs), dict(job.events))
        self._job = None
        self._state = None
        self.last_result = result
        self._release()
        self.on_change(None)
        job.on_done(result)

    # State and application ---------------------------------------------------------------------

    @staticmethod
    def _percent(job: _Job, fraction: float) -> int:
        return round(100 * (job.index + fraction) / len(job.steps))

    def _set_state(self, state: JobState) -> None:
        if state == self._state:
            return
        self._state = state
        self.on_change(state)

    def _hold(self) -> None:
        if self.application is not None:
            self.application.hold()

    def _release(self) -> None:
        if self.application is not None:
            self.application.release()
