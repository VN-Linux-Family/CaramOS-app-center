"""Tests for App Center detection, planning, first-run rules, events and the privileged helper."""

from __future__ import annotations

import dataclasses
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from caramos_app_center import firstrun, helper, runner
from caramos_app_center.catalog import load_catalog, parse_catalog
from caramos_app_center.detect import installed_apps, is_installed, parse_dpkg_status, parse_flatpak_list, zalo_flavour
from caramos_app_center.events import emit, parse_event
from caramos_app_center.plan import FLATPAK_RUNTIME_MB, default_selection, format_size, group_summary, make_plan

ROOT = Path(__file__).parents[1]
DATA = ROOT / "usr/share/caramos-app-center"
CATALOG = load_catalog(DATA / "catalog.json", DATA / "recipes", codename="noble")


def fake_runner(flatpaks: str = "", dpkg: str = ""):
    def run(args: list[str]) -> str:
        return flatpaks if args[0] == "flatpak" else dpkg
    return run


class DetectTests(unittest.TestCase):
    def test_parsers(self) -> None:
        self.assertEqual({"org.onlyoffice.desktopeditors"}, parse_flatpak_list("org.onlyoffice.desktopeditors\n\n"))
        self.assertEqual({"firefox", "vlc"}, parse_dpkg_status("firefox\tinstalled\nvlc:amd64\tinstalled\nzoom\tconfig-files\n"))

    def test_installed_apps_from_flatpak_dpkg_and_zalo_state(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp) / "zalo.json"
            state.write_text(json.dumps({"sha256": "x", "flavour": "full"}), encoding="utf-8")
            installed = installed_apps(
                CATALOG,
                fake_runner("org.onlyoffice.desktopeditors\n", "firefox\tinstalled\ngoogle-chrome-stable\tinstalled\n"),
                zalo_state=state,
            )
        self.assertEqual({"onlyoffice", "firefox", "google-chrome", "zalo-full"}, installed)

    def test_zalo_state_without_flavour_is_the_light_build(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp) / "zalo.json"
            state.write_text(json.dumps({"sha256": "x"}), encoding="utf-8")
            self.assertEqual("light", zalo_flavour(state))
            self.assertEqual("", zalo_flavour(Path(tmp) / "missing.json"))


    def test_a_file_detects_a_choice_about_packages_every_lab_computer_has(self) -> None:
        # Veyon 4.7: veyon-service is installed either way; the recipe's apt pin says which version was chosen.
        app = CATALOG.app("veyon-4-7")
        self.assertEqual({"deb": "veyon-service", "file": "/etc/apt/preferences.d/caramos-veyon-4-7.pref"},
                         dict(app.detect))
        with tempfile.TemporaryDirectory() as tmp:
            pin = Path(tmp) / "caramos-veyon-4-7.pref"
            chosen = dataclasses.replace(app, detect={"deb": "veyon-service", "file": str(pin)})
            self.assertFalse(is_installed(chosen, set(), {"veyon-service"}, ""))
            pin.write_text("Pin-Priority: 1001\n", encoding="utf-8")
            self.assertTrue(is_installed(chosen, set(), {"veyon-service"}, ""))
            self.assertFalse(is_installed(chosen, set(), set(), ""), "a pin without Veyon is no Veyon")

    def test_an_appimage_app_is_installed_only_when_its_file_is_there(self) -> None:
        # The vendor's AppImage under /opt is the app; a launcher that runs it, left behind, does not count.
        with tempfile.TemporaryDirectory() as tmp:
            image = Path(tmp) / "X.AppImage"
            launcher = Path(tmp) / "x.desktop"
            launcher.write_text(f"[Desktop Entry]\nName=X\nExec={image} %U\n", encoding="utf-8")
            chosen = dataclasses.replace(CATALOG.app("vlc"), detect={"appimage": str(image)})
            self.assertFalse(is_installed(chosen, set(), set(), ""))
            image.write_bytes(b"\x7fELF")
            self.assertTrue(is_installed(chosen, set(), set(), ""))
            image.unlink()
            image.mkdir()
            self.assertFalse(is_installed(chosen, set(), set(), ""), "a folder is not the AppImage")


class PlanTests(unittest.TestCase):
    def test_group_summary_in_english_and_vietnamese(self) -> None:
        for args, expected in (((4, 0, 0), "4 apps"), ((4, 1, 0), "4 apps, 1 selected"),
                               ((4, 2, 1), "4 apps, 1 installed, 2 selected"), ((1, 0, 0), "1 app")):
            self.assertEqual(expected, group_summary(*args))
        if shutil.which("msgfmt") is None:
            self.skipTest("msgfmt not installed")
        root = Path(__file__).parents[1]
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / "vi/LC_MESSAGES"
            target.mkdir(parents=True)
            subprocess.run(["msgfmt", "-o", str(target / "caramos-app-center.mo"),
                            str(root / "po/caramos-app-center/vi.po")], check=True)
            code = ("from caramos_app_center.plan import group_summary\n"
                    "print(group_summary(4, 0, 0)); print(group_summary(4, 1, 0)); print(group_summary(4, 2, 1))\n")
            env = dict(os.environ, CARAMOS_APP_CENTER_LOCALEDIR=tmp, LANGUAGE="vi_VN:vi",
                       PYTHONPATH=str(root / "usr/lib/python3/dist-packages"))
            output = subprocess.run([sys.executable, "-c", code], env=env, check=True, capture_output=True, text=True)
        self.assertEqual(["4 ứng dụng", "4 ứng dụng, đã chọn 1", "4 ứng dụng, đã cài 1, đã chọn 2"],
                         output.stdout.splitlines())

    def test_skips_installed_and_preinstalled_and_counts_the_runtime_once(self) -> None:
        plan = make_plan(CATALOG, ["onlyoffice", "brave", "firefox", "google-chrome", "vlc"], {"google-chrome"})
        self.assertEqual(["onlyoffice", "brave", "vlc"], plan.ids)
        self.assertEqual(FLATPAK_RUNTIME_MB, plan.runtime_mb)
        self.assertEqual(1300 + 420 + 80, plan.size_mb)

    def test_no_runtime_when_a_flatpak_app_is_already_installed(self) -> None:
        self.assertEqual(0, make_plan(CATALOG, ["brave"], {"libreoffice"}).runtime_mb)
        self.assertEqual(0, make_plan(CATALOG, ["vlc"], set()).runtime_mb)

    def test_default_selection_ticks_nothing_whatever_is_installed(self) -> None:
        nothing = {step.id: set() for step in CATALOG.steps}
        self.assertEqual(nothing, default_selection(CATALOG, set()))
        self.assertEqual(nothing, default_selection(CATALOG, {"wps-office", "google-chrome"}))

    def test_format_size_uses_the_session_decimal_mark(self) -> None:
        with patch.dict(os.environ, {"LANGUAGE": "vi_VN:vi"}):
            self.assertEqual("1,3 GB", format_size(1300))
        with patch.dict(os.environ, {"LANGUAGE": "en_US:en"}):
            self.assertEqual("1.3 GB", format_size(1300))
            self.assertEqual("2 GB", format_size(2000))
            self.assertEqual("80 MB", format_size(80))


class FirstRunTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)
        self.flag = self.root / "first-run"
        self.flag.touch()
        self.cmdline = self.root / "cmdline"
        self.cmdline.write_text("BOOT_IMAGE=/vmlinuz root=UUID=x ro quiet splash\n", encoding="utf-8")
        self.home = self.root / "home"

    def should_run(self, **overrides) -> bool:
        args = {"home": self.home, "uid": 1000, "flag": self.flag, "cmdline": self.cmdline, **overrides}
        return firstrun.should_run(**args)

    def test_runs_once_per_user_on_iso_installs(self) -> None:
        self.assertTrue(self.should_run())
        firstrun.mark_done(self.home)
        self.assertFalse(self.should_run())

    def test_also_in_the_live_session_for_its_uid_999_user(self) -> None:
        self.cmdline.write_text("boot=casper locale=vi_VN.UTF-8 quiet splash\n", encoding="utf-8")
        self.assertTrue(firstrun.is_live_session(self.cmdline))
        self.assertTrue(self.should_run(uid=999))
        self.assertFalse(self.should_run(uid=998))

    def test_never_on_ota_machines_or_for_system_users(self) -> None:
        self.assertFalse(self.should_run(flag=self.root / "absent"))
        self.assertFalse(self.should_run(uid=0))
        self.assertFalse(self.should_run(uid=999))

    def test_closing_the_picker_is_enough(self) -> None:
        # Later or the window's close button: the picker does not come back at every login (a lab whose students
        # log in automatically saw it at every start, 2026-11-26). Only the offline page asks again, as it says.
        for page in ("wizard", "loading", "link", ""):
            self.assertTrue(firstrun.closing_marks_done(page), page)
        self.assertFalse(firstrun.closing_marks_done("offline"))

    def test_the_window_marks_it_done_when_closed(self) -> None:
        source = (ROOT / "usr/lib/python3/dist-packages/caramos_app_center/ui/window.py").read_text(encoding="utf-8")
        close = source.split("    def _on_close_request(", 1)[1].split("\n    def ", 1)[0]
        hint = close.index("self._show_reopen_hint()")
        marked = close.index("firstrun.mark_done()")
        self.assertLess(close.index("firstrun.closing_marks_done(self.stack.get_visible_child_name()"), marked)
        # Done before the hint, after the hidden install (which marks it done when it finishes).
        self.assertLess(close.index("self.hidden_install = True"), marked)
        self.assertLess(marked, hint)


class LookChooserTests(unittest.TestCase):
    """CaramOS's "Bạn quen dùng máy nào?" (Tùy biến, caramos-customize --first-run) comes before the picker."""

    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.runtime = self.root / "run"
        self.proc = self.root / "proc"
        self.home = self.root / "home"
        for d in (self.runtime, self.proc / "4242", self.proc / "77", self.home):
            d.mkdir(parents=True)
        (self.proc / "4242" / "cmdline").write_bytes(b"/usr/bin/python3\0/usr/bin/caramos-customize\0--first-run\0")
        (self.proc / "77" / "cmdline").write_bytes(b"/usr/bin/bash\0")
        self.addCleanup(self.tmp.cleanup)

    def chooser(self, pid: str | None) -> None:
        f = self.runtime / firstrun.LOOK_CHOOSER
        if pid is None:
            f.unlink(missing_ok=True)
        else:
            f.write_text(pid, encoding="utf-8")

    def test_open_only_while_its_process_runs(self) -> None:
        self.assertFalse(firstrun.look_chooser_open(self.runtime, self.proc))
        self.chooser("4242")
        self.assertTrue(firstrun.look_chooser_open(self.runtime, self.proc))
        for left_behind in ("77", "999", "not a pid"):  # the process ended, or its number went to another one
            self.chooser(left_behind)
            self.assertFalse(firstrun.look_chooser_open(self.runtime, self.proc), left_behind)

    def wait(self, ticks_open: int, *, mark: bool = False, desktop: str = "X-Cinnamon") -> float:
        now = [0.0]

        def sleep(seconds: float) -> None:
            now[0] += seconds
            if now[0] >= ticks_open:
                self.chooser(None)
        if mark:
            (self.home / firstrun.LOOK_MARK).parent.mkdir(parents=True, exist_ok=True)
            (self.home / firstrun.LOOK_MARK).touch()
        firstrun.wait_for_look_chooser(home=self.home, runtime_dir=self.runtime, proc=self.proc, desktop=desktop,
                                       sleep=sleep, clock=lambda: now[0])
        return now[0]

    def test_the_picker_waits_until_the_chooser_closes(self) -> None:
        self.chooser("4242")
        self.assertEqual(5, self.wait(5))
        self.assertEqual(0, self.wait(5))  # nothing open: no wait

    def test_never_for_ever(self) -> None:
        self.chooser(None)
        self.assertEqual(firstrun.LOOK_START_WAIT, self.wait(10**6, mark=True))  # a mark but no chooser comes

    def test_wait_has_no_cap_while_open(self) -> None:
        """CaramOS 1.6.0's welcome (Driver Check, then the look) can stay open long: a driver installing, a person
        reading. The picker waits as long as its process runs, never on top of it."""
        self.chooser("4242")
        self.assertEqual(3 * 60 * 60, self.wait(3 * 60 * 60))  # three hours, past the old 15-minute cap

    def test_on_both_editions_only(self) -> None:
        for desktop, waited in (("X-Cinnamon", 5), ("XFCE", 5), ("GNOME", 0), ("", 0)):
            with self.subTest(desktop=desktop):
                self.chooser("4242")
                self.assertEqual(waited, self.wait(5, desktop=desktop))

    def test_the_first_run_waits_before_its_window(self) -> None:
        source = (ROOT / "usr/lib/python3/dist-packages/caramos_app_center/ui/app.py").read_text(encoding="utf-8")
        main = source.split("def main(", 1)[1]
        self.assertLess(main.index("firstrun.should_run()"), main.index("firstrun.wait_for_look_chooser()"))
        self.assertLess(main.index("firstrun.wait_for_look_chooser()"), main.index("renderer.apply()"))

    def test_should_run_again_after_wait(self) -> None:
        """The welcome's close button writes the picker's done mark while the App Center waits: the picker then does
        not open after it."""
        source = (ROOT / "usr/lib/python3/dist-packages/caramos_app_center/ui/app.py").read_text(encoding="utf-8")
        main = source.split("def main(", 1)[1]
        after = main.split("firstrun.wait_for_look_chooser()", 1)[1]
        self.assertIn("firstrun.should_run()", after.split("renderer.apply()", 1)[0])


class EventTests(unittest.TestCase):
    def test_round_trip_and_rejects_noise(self) -> None:
        stream = io.StringIO()
        emit("progress", stream, id="vlc", percent=140)
        event = parse_event(stream.getvalue())
        self.assertEqual({"event": "progress", "id": "vlc", "percent": 100}, event)
        self.assertIsNone(parse_event("Error executing command as another user"))
        self.assertIsNone(parse_event('{"event": "rm -rf"}'))
        with self.assertRaises(ValueError):
            emit("shell", stream)


class HelperArgumentTests(unittest.TestCase):
    def test_accepts_catalog_style_ids_only(self) -> None:
        self.assertEqual(("install", ["onlyoffice", "vlc"]), helper.parse_args(["install", "onlyoffice", "vlc"]))
        for bad in (["install"], ["purge", "vlc"], ["install", "../../bin/sh"], ["install", "a b"],
                    ["install", "vlc", "vlc"], ["remove", "vlc", "zoom"], ["install", *[f"app{i}" for i in range(41)]]):
            with self.assertRaises(helper.UsageError, msg=bad):
                helper.parse_args(bad)

    def test_apt_status_lines_map_to_progress(self) -> None:
        self.assertEqual(25, helper.apt_progress("dlstatus:1:50.0:Retrieving file 1 of 2"))
        self.assertEqual(75, helper.apt_progress("pmstatus:vlc:50.0:Installing vlc"))
        self.assertIsNone(helper.apt_progress("Reading package lists..."))

    def test_main_refuses_to_run_without_root(self) -> None:
        with patch.object(helper.os, "geteuid", return_value=1000):
            self.assertEqual(helper.EXIT_USAGE, helper.main(["install", "vlc"]))

    def test_runner_calls_the_fixed_helper_path_through_pkexec(self) -> None:
        with patch.dict(os.environ, {}, clear=True):
            self.assertEqual(["/usr/bin/pkexec", runner.HELPER_PATH, "install", "vlc"], runner.helper_command("install", ["vlc"]))


class HelperRunTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.recipes = Path(self._tmp.name)
        self.write_recipe("good", "echo PROGRESS 40\necho fetching\necho PROGRESS 100\n")
        self.write_recipe("bad", "echo fetching\necho 'curl: (6) Could not resolve host' >&2\necho PROGRESS 10\nexit 3\n")
        self.write_recipe("silent", "exit 4\n")
        data = json.loads((DATA / "catalog.json").read_text(encoding="utf-8"))
        base = next(app for app in data["apps"] if app["id"] == "zoom")
        base = {key: value for key, value in base.items() if key != "flathub"}   # each Flathub id once
        apps = []
        for app_id, recipe in (("good-app", "good"), ("bad-app", "bad"), ("silent-app", "silent")):
            app = dict(base, id=app_id, install={"recipe": recipe}, detect={"deb": app_id})
            apps.append(app)
        apps.append(next(app for app in data["apps"] if app["id"] == "firefox"))
        self.catalog = parse_catalog({"schema": 1, "apps": apps, "categories": data["categories"], "steps": []},
                                     self.recipes)

    def write_recipe(self, name: str, body: str) -> None:
        path = self.recipes / name
        path.write_text("#!/bin/sh\n" + body, encoding="utf-8")
        path.chmod(0o755)

    def run_helper(self, ids: list[str]) -> tuple[int, list[dict]]:
        stream = io.StringIO()
        runner = helper.Helper(self.catalog, self.recipes, stream)
        runner.dependencies_broken = lambda: False  # never the test machine's own apt-get check (helper.APT_CHECK)
        code = runner.run("install", ids)
        return code, [json.loads(line) for line in stream.getvalue().splitlines()]

    def test_streams_progress_and_logs_and_carries_on_after_a_failure(self) -> None:
        code, events = self.run_helper(["bad-app", "good-app"])
        self.assertEqual(helper.EXIT_FAILED, code)
        kinds = [(e["event"], e.get("id")) for e in events]
        self.assertIn(("log", "bad-app"), kinds)
        # The last line the recipe printed is the reason the App Center shows.
        self.assertIn({"event": "done", "id": "bad-app", "ok": False, "error": "curl: (6) Could not resolve host",
                       "code": "network"}, events)
        self.assertIn({"event": "progress", "id": "good-app", "percent": 40, "message": ""}, events)
        self.assertIn({"event": "log", "id": "good-app", "line": "fetching"}, events)
        self.assertIn({"event": "done", "id": "good-app", "ok": True}, events)
        self.assertEqual({"event": "finished", "ok": False, "failed": ["bad-app"]}, events[-1])

    def test_a_recipe_that_prints_nothing_reports_its_exit_code(self) -> None:
        code, events = self.run_helper(["silent-app"])
        self.assertEqual(helper.EXIT_FAILED, code)
        self.assertIn({"event": "done", "id": "silent-app", "ok": False, "error": "silent install exited with 4"}, events)

    def test_unknown_and_preinstalled_apps_are_reported_not_run(self) -> None:
        code, events = self.run_helper(["firefox", "nope"])
        self.assertEqual(helper.EXIT_FAILED, code)
        self.assertIn({"event": "done", "id": "nope", "ok": False, "error": "unknown app"}, events)
        firefox = next(e for e in events if e["event"] == "done" and e["id"] == "firefox")
        self.assertFalse(firefox["ok"])

    def test_flatpak_apps_use_the_system_installation(self) -> None:
        catalog = CATALOG
        stream = io.StringIO()
        calls = []

        def fake_install(app_id, on_progress, on_log):
            calls.append(app_id)
            on_progress(50, "Downloading")
            on_progress(100, "")

        runner = helper.Helper(catalog, DATA / "recipes", stream)
        runner.dependencies_broken = lambda: False  # never the test machine's own apt-get check (helper.APT_CHECK)
        # Flatpak and Flathub as CaramOS has them: the test must not depend on the machine running it (the CI runner
        # has no Flatpak, and the helper would try to install it).
        runner.flathub_state = lambda: helper.flatpak_ops.READY
        with patch.object(helper.flatpak_ops, "install", side_effect=fake_install):
            code = runner.run("install", ["onlyoffice"])
        self.assertEqual(helper.EXIT_OK, code)
        self.assertEqual(["org.onlyoffice.desktopeditors"], calls)
        self.assertIn('"percent": 50', stream.getvalue())


if __name__ == "__main__":
    unittest.main()
