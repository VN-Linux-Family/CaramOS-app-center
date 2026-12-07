"""One helper job at a time (ui/jobs.py), the --page argument and the launcher's right-click items, without GTK.
Tests run without a .mo file, so they assert the English msgids."""

from __future__ import annotations

import io
import unittest
from contextlib import redirect_stderr
from pathlib import Path

from caramos_app_center.ui import app
from caramos_app_center.ui.jobs import JobController, JobResult, JobState, finished_text, waiting_message

ROOT = Path(__file__).parents[1]
WAITING = "Waiting for another program that is installing updates to finish…"


class FakeRun:
    """A helper run the test drives: its events and its exit come when the test says."""

    def __init__(self, action: str, ids: list[str], on_event, on_exit) -> None:
        self.action, self.ids = action, ids
        self.on_event, self.on_exit = on_event, on_exit

    def event(self, kind: str, **fields) -> None:
        self.on_event({"event": kind, **fields})

    def exit(self, code: int, cancelled: bool = False) -> None:
        self.on_exit(code, cancelled)


class Runs:
    def __init__(self) -> None:
        self.started: list[FakeRun] = []

    def __call__(self, action: str, ids: list[str], on_event, on_exit) -> FakeRun:
        run = FakeRun(action, ids, on_event, on_exit)
        self.started.append(run)
        return run


class FakeApplication:
    def __init__(self) -> None:
        self.holds = 0
        self.releases = 0

    def hold(self) -> None:
        self.holds += 1

    def release(self) -> None:
        self.releases += 1


class JobControllerTest(unittest.TestCase):
    def setUp(self) -> None:
        self.runs = Runs()
        self.states: list[JobState | None] = []
        self.results: list[JobResult] = []
        self.jobs = JobController(self.states.append, run_factory=self.runs)

    def start(self, steps, *, title: str = "Updating Zalo", entry_ids=("catalog:zalo-full",), quiet: bool = False,
              jobs: JobController | None = None) -> bool:
        return (jobs or self.jobs).start(steps, title=title, entry_ids=entry_ids, on_done=self.results.append,
                                         quiet=quiet)

    def test_one_job_at_a_time(self) -> None:
        self.assertFalse(self.jobs.busy)
        self.assertTrue(self.start([("recipe-reinstall", ["zalo-full"])]))
        self.assertTrue(self.jobs.busy)
        self.assertEqual(JobState("Updating Zalo", 0, "", ("catalog:zalo-full",), 1, 1), self.jobs.state)
        self.assertEqual([self.jobs.state], self.states)
        # A second job is refused while the first runs, and never reaches the helper.
        self.assertFalse(self.start([("pkg-remove", ["nginx"])], title="Removing nginx"))
        self.assertEqual([("recipe-reinstall", ["zalo-full"])], [(run.action, run.ids) for run in self.runs.started])
        run = self.runs.started[0]
        run.event("done", id="zalo-full", ok=True)
        run.exit(0)
        self.assertFalse(self.jobs.busy)
        self.assertIsNone(self.jobs.state)
        self.assertIsNone(self.states[-1])
        self.assertEqual([JobResult(True, False, [], {}, [])], self.results)
        self.assertTrue(self.start([("pkg-remove", ["nginx"])], title="Removing nginx"))

    def test_steps_run_in_order_and_failures_collected(self) -> None:
        steps = [("pkg-upgrade", ["nginx", "git"]), ("flathub-update", ["org.kde.krita"]),
                 ("recipe-reinstall", ["zalo-full"])]
        self.start(steps, title="Updating 4 apps", entry_ids=("deb:nginx", "deb:git", "flatpak:org.kde.krita"))
        self.assertEqual(1, len(self.runs.started))  # one after the other, never side by side
        first = self.runs.started[0]
        self.assertEqual(("pkg-upgrade", ["nginx", "git"]), (first.action, first.ids))
        first.event("start", id="packages", index=1, total=1, action="pkg-upgrade")
        first.event("progress", id="packages", percent=50, message="")
        self.assertEqual((1, 3, 17), (self.jobs.state.step, self.jobs.state.steps, self.jobs.state.percent))
        first.event("log", id="packages", line="Setting up nginx (1.24.0-2ubuntu7.1) ...")
        first.event("done", id="nginx", ok=True)
        first.event("done", id="git", ok=False, error="dpkg failed", code="broken-packages")
        first.exit(1)
        # A failed step does not stop the rest.
        second = self.runs.started[1]
        self.assertEqual(("flathub-update", ["org.kde.krita"]), (second.action, second.ids))
        self.assertEqual((2, 33), (self.jobs.state.step, self.jobs.state.percent))
        second.event("start", id="org.kde.krita", index=1, total=1, action="flathub-update")
        second.event("done", id="org.kde.krita", ok=True)
        second.exit(0)
        third = self.runs.started[2]
        self.assertEqual(("recipe-reinstall", ["zalo-full"]), (third.action, third.ids))
        third.event("done", id="zalo-full", ok=False, error="download failed")
        third.exit(1)
        self.assertEqual(1, len(self.results))
        result = self.results[0]
        self.assertFalse(result.ok)
        self.assertFalse(result.cancelled)
        self.assertEqual(["git", "zalo-full"], result.failed)
        self.assertEqual({"git": "broken-packages"}, result.codes)
        self.assertEqual(["Setting up nginx (1.24.0-2ubuntu7.1) ..."], result.logs)
        self.assertFalse(self.jobs.busy)

    def test_a_step_that_fails_without_saying_why_fails_the_job(self) -> None:
        # The helper refused its arguments or died: no done event, a non-zero exit.
        self.start([("apt-refresh", []), ("pkg-upgrade", ["nginx"])], title="Checking for updates", entry_ids=())
        self.runs.started[0].exit(2)
        self.runs.started[1].event("done", id="nginx", ok=True)
        self.runs.started[1].exit(0)
        self.assertEqual([JobResult(False, False, [], {}, [])], self.results)

    def test_a_helper_that_cannot_start_fails_its_step_only(self) -> None:
        def factory(action, ids, on_event, on_exit):
            if action == "pkg-upgrade":
                raise OSError("pkexec is missing")
            return self.runs(action, ids, on_event, on_exit)

        self.jobs.run_factory = factory
        self.start([("pkg-upgrade", ["nginx"]), ("flathub-update", ["org.kde.krita"])], entry_ids=())
        self.assertEqual(["flathub-update"], [run.action for run in self.runs.started])
        self.runs.started[0].exit(0)
        result = self.results[0]
        self.assertFalse(result.ok)
        self.assertIn("pkexec is missing", " ".join(result.logs))
        self.assertFalse(self.jobs.busy)

    def test_a_run_that_ends_at_once_does_not_stay_busy(self) -> None:
        # The real helper answers later through the main loop; a run that calls back before it returns works too.
        def factory(action, ids, on_event, on_exit):
            on_event({"event": "done", "id": ids[0], "ok": True})
            on_exit(0, False)
            return object()

        self.jobs.run_factory = factory
        self.start([("pkg-upgrade", ["nginx"]), ("pkg-upgrade", ["git"])], entry_ids=())
        self.assertFalse(self.jobs.busy)
        self.assertEqual([JobResult(True, False, [], {}, [])], self.results)

    def test_cancelled_auth_reports_cancelled(self) -> None:
        self.start([("pkg-remove", ["nginx"]), ("flathub-remove", ["org.kde.krita"])], title="Removing 2 apps")
        self.runs.started[0].exit(126, cancelled=True)
        self.assertEqual(1, len(self.results))
        result = self.results[0]
        self.assertTrue(result.cancelled)
        self.assertFalse(result.ok)
        self.assertEqual([], result.failed)
        # No password, so the second step does not ask for it again.
        self.assertEqual(1, len(self.runs.started))
        self.assertFalse(self.jobs.busy)
        self.assertIsNone(self.states[-1])

    def test_failed_done_events_are_kept_for_the_dialog(self) -> None:
        # pkg-* verbs: one start with the id "packages", then a done event for each package.
        self.start([("pkg-remove", ["nginx", "nginx-common"])], title="Removing nginx", entry_ids=("deb:nginx",))
        run = self.runs.started[0]
        run.event("start", id="packages", index=1, total=1, action="pkg-remove")
        refusal = {"ok": False, "error": "this would remove something the system needs", "code": "locked"}
        run.event("done", id="nginx", **refusal)
        run.event("done", id="nginx-common", **refusal)
        # The history line could not be written: a log line after the last done event, nothing more.
        run.event("log", id="packages", line="Could not write /var/log/caramos-app-center/history.jsonl")
        run.exit(1)
        result = self.results[0]
        self.assertEqual(["nginx", "nginx-common"], result.failed)
        self.assertEqual({"event": "done", "id": "nginx", **refusal}, result.events["nginx"])
        self.assertEqual({"nginx", "nginx-common"}, set(result.events))
        self.assertEqual(["Could not write /var/log/caramos-app-center/history.jsonl"], result.logs)

    def test_attach_external_names_its_entry_and_can_be_quiet(self) -> None:
        # The entry page's actions that need no password: the job bar opens their entry; a service only spins.
        self.jobs.attach_external("Removing Krita", entry_ids=("flatpak:org.kde.krita",))
        self.assertEqual(JobState("Removing Krita", 0, "", ("flatpak:org.kde.krita",), 0, 0), self.jobs.state)
        self.jobs.release_external()
        self.jobs.attach_external("pipewire.service", entry_ids=("deb:pipewire",), quiet=True)
        self.assertTrue(self.jobs.state.quiet)
        self.jobs.release_external()
        self.assertIsNone(self.jobs.state)

    def test_external_work_reports_its_result(self) -> None:
        # An action of the person's own account ends like a helper job: last_result says how it went (the window's
        # notification when it was closed meanwhile); work with nothing to report leaves none, not an older job's.
        self.start([("pkg-upgrade", ["nginx"])])
        self.runs.started[0].exit(0)
        self.assertTrue(self.jobs.last_result.ok)
        self.jobs.attach_external("Checking before removing nginx…", entry_ids=("deb:nginx",))
        self.assertIsNone(self.jobs.last_result)
        self.jobs.release_external()
        self.assertIsNone(self.jobs.last_result)
        updated = JobResult(True, False, [], {}, [])
        self.jobs.attach_external("Updating Krita", entry_ids=("flatpak:org.kde.krita",))
        self.jobs.release_external(updated)
        self.assertIs(updated, self.jobs.last_result)

    def test_attach_external_names_the_apps(self) -> None:
        self.jobs.attach_external("Installing VS Code", app_ids=("com.visualstudio.code",), action="install")
        self.assertEqual(("com.visualstudio.code",), self.jobs.state.app_ids)
        self.assertEqual("install", self.jobs.state.action)
        self.assertEqual(0, self.jobs.state.steps)

    def test_update_external_sets_a_percent_and_a_bar(self) -> None:
        self.jobs.attach_external("Installing VS Code", app_ids=("com.visualstudio.code",), action="install")
        self.jobs.update_external(45)
        self.assertEqual(45, self.jobs.state.percent)
        self.assertEqual(1, self.jobs.state.steps)
        self.assertEqual(self.jobs.state, self.states[-1])
        self.jobs.update_external(140)
        self.assertEqual(100, self.jobs.state.percent)
        self.assertEqual(self.jobs.state, self.states[-1])
        self.jobs.update_external(-3)
        self.assertEqual(0, self.jobs.state.percent)
        self.assertEqual(self.jobs.state, self.states[-1])
        self.assertEqual(("com.visualstudio.code",), self.jobs.state.app_ids)

    def test_update_external_without_an_external_job_does_nothing(self) -> None:
        self.jobs.update_external(10)
        self.assertIsNone(self.jobs.state)
        self.assertEqual([], self.states)

    def test_start_carries_app_ids(self) -> None:
        self.assertTrue(self.jobs.start([("remove", ["vlc"])], title="Removing VLC", entry_ids=(),
                                        on_done=self.results.append, app_ids=("vlc",), action="remove"))
        self.assertEqual(("vlc",), self.jobs.state.app_ids)
        self.assertEqual("remove", self.jobs.state.action)

    def test_attach_external_blocks_start(self) -> None:
        # The picker's install page runs its own helper; the controller only knows that the helper is taken.
        self.jobs.attach_external("Installing 3 apps")
        self.assertTrue(self.jobs.busy)
        self.assertEqual(JobState("Installing 3 apps", 0, "", (), 0, 0), self.jobs.state)
        self.assertEqual([self.jobs.state], self.states)
        self.assertFalse(self.start([("pkg-upgrade", ["nginx"])]))
        self.assertEqual([], self.runs.started)
        with self.assertRaises(RuntimeError):
            self.jobs.attach_external("Installing VLC")
        self.jobs.release_external()
        self.assertFalse(self.jobs.busy)
        self.assertIsNone(self.states[-1])
        self.assertEqual([], self.results)
        self.assertTrue(self.start([("pkg-upgrade", ["nginx"])]))
        with self.assertRaises(RuntimeError):
            self.jobs.attach_external("Installing VLC")

    def test_busy_job_holds_and_releases_application(self) -> None:
        application = FakeApplication()
        jobs = JobController(self.states.append, run_factory=self.runs, application=application)
        self.start([("pkg-upgrade", ["nginx"]), ("flathub-update", ["org.kde.krita"])], jobs=jobs)
        self.assertEqual((1, 0), (application.holds, application.releases))
        self.runs.started[0].exit(0)
        self.assertEqual((1, 0), (application.holds, application.releases))  # held for the whole job
        self.runs.started[1].exit(0)
        self.assertEqual((1, 1), (application.holds, application.releases))
        jobs.attach_external("Installing VLC")
        self.assertEqual((2, 1), (application.holds, application.releases))
        jobs.release_external()
        jobs.release_external()   # nothing attached any more: nothing more to release
        self.assertEqual((2, 2), (application.holds, application.releases))
        self.start([("pkg-remove", ["nginx"])], jobs=jobs)
        self.runs.started[2].exit(126, cancelled=True)
        self.assertEqual((3, 3), (application.holds, application.releases))

    def test_job_reports_waiting_for_lock(self) -> None:
        # Mint's Update Manager holds the dpkg lock: apt waits up to 600 s and says so; the job says it in words.
        self.start([("pkg-upgrade", ["nginx"])], title="Updating nginx", entry_ids=("deb:nginx",))
        run = self.runs.started[0]
        run.event("log", id="packages",
                  line="Waiting for cache lock: Could not get lock /var/lib/dpkg/lock-frontend")
        self.assertEqual(WAITING, self.jobs.state.message)
        self.assertEqual(self.jobs.state, self.states[-1])
        run.event("progress", id="packages", percent=10, message="")
        self.assertEqual("", self.jobs.state.message)  # the lock came free
        self.assertEqual(10, self.jobs.state.percent)
        self.assertEqual(WAITING, waiting_message("E: Could not get lock /var/lib/dpkg/lock. It is held by process "
                                                  "2803 (mintUpdate)"))
        self.assertEqual("", waiting_message("Setting up nginx (1.24.0-2ubuntu7.1) ..."))

    def test_quiet_job_stays_out_of_the_sidebar(self) -> None:
        # Starting or stopping a service: a spinner in place instead of the sidebar's bar.
        self.start([("service", ["stop", "nginx.service"])], title="Stopping nginx", quiet=True)
        self.assertTrue(self.jobs.busy)
        self.assertTrue(self.jobs.state.quiet)
        self.runs.started[0].exit(0)
        self.assertIsNone(self.states[-1])   # the window still hears that the helper is free
        self.assertTrue(self.results[0].ok)

    def test_finished_text(self) -> None:
        self.assertEqual("The App Center has finished.", finished_text(JobResult(True, False, [], {}, [])))
        self.assertEqual("Some of it could not be done. Open the App Center to see what.",
                         finished_text(JobResult(False, False, ["git"], {}, [])))
        self.assertEqual("Authentication was cancelled. Nothing was changed.",
                         finished_text(JobResult(False, True, [], {}, [])))


class CommandLineTest(unittest.TestCase):
    def test_page_argument(self) -> None:
        self.assertEqual("installed", app.parse_args(["--page", "installed"]).page)
        self.assertEqual("updates", app.parse_args(["--page", "updates"]).page)
        self.assertIsNone(app.parse_args([]).page)
        with redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
            app.parse_args(["--page", "x"])
        # --store opened the hidden store list; Find apps took its place.
        self.assertEqual("search", app.parse_args(["--store"]).page)

    def test_desktop_actions(self) -> None:
        lines = (ROOT / "usr/share/applications/caramos-app-center.desktop").read_text(encoding="utf-8").splitlines()
        self.assertIn("Actions=installed;updates;", lines)
        for action, english, vietnamese in (("installed", "Installed apps", "Ứng dụng đã cài"),
                                            ("updates", "App updates", "Cập nhật ứng dụng")):
            group = lines[lines.index(f"[Desktop Action {action}]") + 1:]
            group = group[:next((i for i, line in enumerate(group) if line.startswith("[")), len(group))]
            self.assertIn(f"Name={english}", group)
            self.assertIn(f"Name[vi]={vietnamese}", group)
            self.assertIn(f"Exec=/usr/bin/caramos-app-center --page {action}", group)


if __name__ == "__main__":
    unittest.main()
