"""Actions that need no password: autostart, user Flatpaks, user services, logs, data size, own AppImages."""

from __future__ import annotations

import os
import tempfile
import unittest
import unittest.mock
from datetime import datetime
from pathlib import Path

from caramos_app_center import desktop_files, helper_actions, useractions
from caramos_app_center.desktop_files import AutostartItem
from caramos_app_center.model import Entry, Kind, Tab


def entry(**fields) -> Entry:
    return Entry(id="x", name="X", kind=Kind.APP, tab=Tab.YOURS, section="s", **fields)


class Fake:
    """A command runner: records every argv, answers from a table of (code, output)."""

    def __init__(self, answers=None, default=(0, "")):
        self.calls: list[list[str]] = []
        self.answers = answers or {}
        self.default = default

    def __call__(self, args):
        self.calls.append(list(args))
        for prefix, answer in self.answers.items():
            if args[:len(prefix)] == list(prefix):
                return answer
        return self.default


class JournalTests(unittest.TestCase):
    def test_journal_lines(self):
        run = Fake(default=(0, "2026-12-05T10:00:00+0700 pc a[1]: one\n2026-12-05T10:00:01+0700 pc a[1]: two\n"))
        lines, readable = useractions.read_journal("a.service", "system", run)
        self.assertEqual(len(lines), 2)
        self.assertTrue(readable)
        self.assertEqual(run.calls, [["journalctl", "-u", "a.service", "-n", "200", "-o", "short-iso", "--no-pager"]])

    def test_journal_user_scope(self):
        run = Fake()
        useractions.read_journal("a.service", "user", run)
        self.assertEqual(run.calls[0][:3], ["journalctl", "--user", "-u"])

    def test_journal_unreadable_detected(self):
        for text in ("No journal files were found.\n", "-- No entries --\nHint: You are currently not seeing messages "
                     "from other users and the system.\n      Users in groups 'adm' can see all messages.\n",
                     "Warning: insufficient permissions to access journal\n"):
            with self.subTest(text=text):
                self.assertEqual(useractions.read_journal("a.service", "system", Fake(default=(0, text))), ([], False))

    def test_journal_empty_but_readable(self):
        self.assertEqual(useractions.read_journal("a.service", "system", Fake(default=(0, "-- No entries --\n"))),
                         ([], True))

    def test_hint_dropped_when_lines_exist(self):
        text = "2026-12-05T10:00:00+0700 pc a: hi\nHint: You are currently not seeing messages from other users.\n"
        lines, readable = useractions.read_journal("a.service", "system", Fake(default=(0, text)))
        self.assertEqual(lines, ["2026-12-05T10:00:00+0700 pc a: hi"])
        self.assertTrue(readable)

    def test_bad_unit_or_scope_runs_nothing(self):
        run = Fake()
        for unit, scope in (("-x.service", "system"), ("a b.service", "system"), ("a.service", "root"), ("a.sock", "user")):
            self.assertEqual(useractions.read_journal(unit, scope, run), ([], False))
        self.assertEqual(run.calls, [])


class UnitTests(unittest.TestCase):
    def test_unit_details_parse(self):
        out = ("ActiveState=active\nSubState=running\nActiveEnterTimestamp=@1764900000\nResult=success\n"
               "UnitFileState=enabled\nId=a.service\n")
        run = Fake(default=(0, out))
        d = useractions.unit_details("a.service", "user", run)
        self.assertEqual((d.active, d.sub, d.result, d.file_state), ("active", "running", "success", "enabled"))
        self.assertEqual(d.since, datetime.fromtimestamp(1764900000))
        # The helper locks a unit by its own name, whatever it was asked through (dbus-org.bluez.service is
        # bluetooth.service).
        self.assertEqual("a.service", d.unit_id)
        self.assertEqual(run.calls, [["systemctl", "--user", "show", "-p",
                                      "ActiveState,SubState,ActiveEnterTimestamp,Result,UnitFileState,Id",
                                      "--timestamp=unix", "--", "a.service"]])

    def test_since_none_when_empty_or_zero(self):
        for stamp in ("", "@0", "0"):
            with self.subTest(stamp=stamp):
                d = useractions.unit_details("a.service", "system", Fake(default=(0, f"ActiveEnterTimestamp={stamp}\n")))
                self.assertIsNone(d.since)

    def test_unit_details_failure_and_bad_name(self):
        self.assertEqual(useractions.unit_details("a.service", "system", Fake(default=(1, ""))),
                         useractions.UnitDetails("", "", None, "", ""))
        run = Fake()
        useractions.unit_details("../x.service", "system", run)
        self.assertEqual(run.calls, [])

    def test_systemctl_user(self):
        run = Fake()
        self.assertTrue(useractions.systemctl_user("restart", "a.service", run))
        self.assertEqual(run.calls, [["systemctl", "--user", "restart", "--", "a.service"]])
        self.assertFalse(useractions.systemctl_user("restart", "a.service", Fake(default=(1, ""))))

    def test_enable_and_disable(self):
        run = Fake()
        for verb in ("enable", "disable"):
            self.assertTrue(useractions.systemctl_user(verb, "a.service", run))
        self.assertEqual(run.calls, [["systemctl", "--user", "enable", "--", "a.service"],
                                     ["systemctl", "--user", "disable", "--", "a.service"]])

    def test_systemctl_user_refuses(self):
        run = Fake()
        for verb, unit in (("mask", "a.service"), ("start", "-a.service"), ("start", "a;b.service"), ("start", "a.mount")):
            self.assertFalse(useractions.systemctl_user(verb, unit, run))
        self.assertEqual(run.calls, [])

    def test_same_pattern_as_helper(self):
        self.assertIs(useractions.units.ACTION_UNIT_RE, helper_actions.UNIT_RE)


class FakeModeTests(unittest.TestCase):
    """`make run` (CARAMOS_APP_CENTER_FAKE_HELPER=1) works over the scan fixture: nothing of this computer is run,
    changed or deleted, whatever is clicked."""

    def setUp(self):
        environ = unittest.mock.patch.dict(os.environ, {"CARAMOS_APP_CENTER_FAKE_HELPER": "1"})
        environ.start()
        self.addCleanup(environ.stop)
        ran = unittest.mock.patch("subprocess.run", side_effect=AssertionError("a command ran"))
        ran.start()
        self.addCleanup(ran.stop)

    def test_no_command_runs(self):
        self.assertTrue(useractions.systemctl_user("stop", "pipewire.service"))
        self.assertTrue(useractions.flatpak_user("uninstall", "org.kde.krita"))
        self.assertEqual(([], True), useractions.read_journal("nginx.service", "system"))
        self.assertEqual(useractions.UnitDetails("", "", None, "", ""), useractions.unit_details("a.service", "user"))

    def test_nothing_is_written_or_deleted(self):
        with tempfile.TemporaryDirectory() as home:
            image = Path(home, "Zalo.AppImage")
            image.write_bytes(b"x")
            item = AutostartItem("flameshot.desktop", "Flameshot", "", "", "flameshot", True, "", "", False)
            useractions.toggle_autostart(item, False, Path(home))
            self.assertTrue(useractions.remove_user_appimage(entry(appimage=str(image)), Path(home)))
            self.assertEqual(["Zalo.AppImage"], os.listdir(home))


class FlatpakTests(unittest.TestCase):
    def test_user_flatpak_commands(self):
        run = Fake()
        app = "org.mozilla.firefox"
        self.assertTrue(useractions.flatpak_user("uninstall", app, run))
        self.assertTrue(useractions.flatpak_user("update", app, run))
        self.assertEqual(run.calls, [
            ["flatpak", "uninstall", "--user", "-y", "--noninteractive", "--", app],
            ["flatpak", "uninstall", "--user", "-y", "--noninteractive", "--unused"],
            ["flatpak", "update", "--user", "-y", "--noninteractive", "--", app]])

    def test_user_runtimes_stay_when_the_app_could_not_go(self):
        run = Fake(default=(1, ""))
        self.assertFalse(useractions.flatpak_user("uninstall", "org.mozilla.firefox", run))
        self.assertEqual(1, len(run.calls))

    def test_reinstall_uses_origin(self):
        app = "org.mozilla.firefox"
        run = Fake({("flatpak", "info"): (0, "my-remote\n")})
        self.assertTrue(useractions.flatpak_user("reinstall", app, run))
        self.assertEqual(run.calls[0], ["flatpak", "info", "--user", "--show-origin", "--", app])
        self.assertEqual(run.calls[1], ["flatpak", "install", "--user", "-y", "--noninteractive", "--reinstall",
                                        "my-remote", app])

    def test_reinstall_falls_back_to_flathub(self):
        app = "org.mozilla.firefox"
        run = Fake({("flatpak", "info"): (1, "")})
        self.assertTrue(useractions.flatpak_user("reinstall", app, run))
        self.assertEqual(run.calls[1][-2:], ["flathub", app])

    def test_reinstall_ignores_odd_origin(self):
        app = "org.mozilla.firefox"
        run = Fake({("flatpak", "info"): (0, "--system\n")})
        useractions.flatpak_user("reinstall", app, run)
        self.assertEqual(run.calls[1][-2:], ["flathub", app])

    def test_never_system_and_refuses_bad(self):
        run = Fake()
        for verb, app in (("remove", "org.a.B"), ("update", "--system"), ("update", "a b"), ("update", "../x"),
                          ("uninstall", "")):
            self.assertFalse(useractions.flatpak_user(verb, app, run))
        self.assertEqual(run.calls, [])
        useractions.flatpak_user("update", "org.a.Bc", run)
        self.assertNotIn("--system", run.calls[0])

    def test_failure_is_false(self):
        self.assertFalse(useractions.flatpak_user("update", "org.a.Bc", Fake(default=(1, ""))))


class AutostartTests(unittest.TestCase):
    def test_toggle_autostart_round_trip(self):
        # Off is each desktop's own switch: Linux Mint's key in Cinnamon, Session and Startup's Hidden in Xfce.
        for desktop, hidden in (("X-Cinnamon", "Hidden=false"), ("XFCE", "Hidden=true")):
            with self.subTest(desktop), tempfile.TemporaryDirectory() as tmp, \
                    unittest.mock.patch.dict(os.environ, {"XDG_CURRENT_DESKTOP": desktop}):
                home = Path(tmp)
                system = home / "sys.desktop"
                system.write_text("[Desktop Entry]\nType=Application\nName=Zed\nName[vi]=Zét\nExec=zed\n")
                item = AutostartItem("zed.desktop", "Zed", "", "", "zed", True, str(system), "", False)
                useractions.toggle_autostart(item, False, home)
                target = home / ".config" / "autostart" / "zed.desktop"
                text = target.read_text()
                self.assertIn(hidden, text)
                self.assertIn("X-GNOME-Autostart-enabled=false", text)
                self.assertIn("Name[vi]=Zét", text)
                off = AutostartItem("zed.desktop", "Zed", "", "", "zed", False, str(system), str(target), False)
                useractions.toggle_autostart(off, True, home)
                self.assertIn("Hidden=false", target.read_text())


class DataSizeTests(unittest.TestCase):
    def test_data_size_counts_flatpak_dir(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            d = home / ".var" / "app" / "org.a.Bc" / "data"
            d.mkdir(parents=True)
            (d / "one").write_bytes(b"x" * 100)
            (d.parent / "two").write_bytes(b"y" * 50)
            self.assertEqual(useractions.data_size(entry(flatpak_id="org.a.Bc"), home), 150)

    def test_symlinks_not_followed(self):
        with tempfile.TemporaryDirectory() as tmp, tempfile.TemporaryDirectory() as other:
            home = Path(tmp)
            d = home / ".var" / "app" / "org.a.Bc"
            d.mkdir(parents=True)
            (Path(other) / "big").write_bytes(b"z" * 1000)
            (d / "link").symlink_to(Path(other))
            (d / "flink").symlink_to(Path(other) / "big")
            self.assertEqual(useractions.data_size(entry(flatpak_id="org.a.Bc"), home), 0)

    def test_none_when_missing_or_unknown(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            self.assertIsNone(useractions.data_size(entry(flatpak_id="org.a.Bc"), home))
            self.assertIsNone(useractions.data_size(entry(), home))
            self.assertIsNone(useractions.data_size(entry(flatpak_id="../../etc"), home))

    def test_zalo_config(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            self.assertIsNone(useractions.data_size(entry(catalog_id="zalo-full"), home))
            (home / ".config" / "Zalo").mkdir(parents=True)
            (home / ".config" / "Zalo" / "f").write_bytes(b"q" * 7)
            self.assertEqual(useractions.data_size(entry(catalog_id="zalo-full"), home), 7)

    def test_too_many_files_is_none(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            d = home / ".var" / "app" / "org.a.Bc"
            d.mkdir(parents=True)
            for i in range(5):
                (d / str(i)).write_bytes(b"1")
            old = useractions.MAX_FILES
            useractions.MAX_FILES = 3
            try:
                self.assertIsNone(useractions.data_size(entry(flatpak_id="org.a.Bc"), home))
            finally:
                useractions.MAX_FILES = old

    def test_unreadable_is_none(self):
        if os.geteuid() == 0:
            self.skipTest("root reads everything")
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            d = home / ".var" / "app" / "org.a.Bc"
            (d / "sub").mkdir(parents=True)
            (d / "sub" / "f").write_bytes(b"1")
            (d / "sub").chmod(0)
            try:
                self.assertIsNone(useractions.data_size(entry(flatpak_id="org.a.Bc"), home))
            finally:
                (d / "sub").chmod(0o700)


class AppImageTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self._out = tempfile.TemporaryDirectory()
        self.home = Path(self._tmp.name).resolve()
        self.out = Path(self._out.name).resolve()
        (self.home / "Applications").mkdir()
        (self.home / ".local/share/applications").mkdir(parents=True)
        self.image = self.home / "Applications" / "Foo.AppImage"
        self.image.write_bytes(b"elf")
        self.launcher = self.home / ".local/share/applications/foo.desktop"
        self.launcher.write_text("[Desktop Entry]\n")

    def tearDown(self):
        self._tmp.cleanup()
        self._out.cleanup()

    def test_removes_image_and_launcher(self):
        e = entry(appimage=str(self.image), launchers=("foo.desktop",))
        self.assertTrue(useractions.remove_user_appimage(e, self.home))
        self.assertFalse(self.image.exists())
        self.assertFalse(self.launcher.exists())

    def test_the_launchers_it_deletes_are_those_in_the_home_folder(self):
        # What the removal dialog names (review Minor 11): the launchers remove_user_appimage deletes with the file.
        e = entry(appimage=str(self.image), launchers=("foo.desktop", "org.gnome.Foo.desktop"))
        self.assertEqual([str(self.launcher)], useractions.appimage_launchers(e, self.home))
        self.assertEqual([], useractions.appimage_launchers(entry(appimage=str(self.image)), self.home))
        self.assertEqual([], useractions.appimage_launchers(entry(appimage=str(self.image),
                                                                  launchers=("../foo.desktop",)), self.home))
        self.assertTrue(useractions.remove_user_appimage(e, self.home))
        self.assertFalse(self.launcher.exists())

    def test_appimage_outside_home_refused(self):
        outside = self.out / "Foo.AppImage"
        outside.write_bytes(b"elf")
        e = entry(appimage=str(outside), launchers=("foo.desktop",))
        self.assertFalse(useractions.remove_user_appimage(e, self.home))
        self.assertTrue(outside.exists())
        self.assertTrue(self.launcher.exists())

    def test_symlink_to_outside_refused(self):
        target = self.out / "real.AppImage"
        target.write_bytes(b"elf")
        link = self.home / "Applications" / "Link.AppImage"
        link.symlink_to(target)
        e = entry(appimage=str(link), launchers=("foo.desktop",))
        self.assertFalse(useractions.remove_user_appimage(e, self.home))
        self.assertTrue(target.exists())
        self.assertTrue(link.is_symlink())
        self.assertTrue(self.launcher.exists())

    def test_launcher_outside_home_refused(self):
        outside = self.out / "foo.desktop"
        outside.write_text("[Desktop Entry]\n")
        (self.home / ".local/share/applications/evil.desktop").unlink(missing_ok=True)
        (self.home / ".local/share/applications/evil.desktop").symlink_to(outside)
        e = entry(appimage=str(self.image), launchers=("evil.desktop",))
        self.assertFalse(useractions.remove_user_appimage(e, self.home))
        self.assertTrue(outside.exists())
        self.assertTrue(self.image.exists())

    def test_in_home_symlink_appimage_refused(self):
        real = self.home / "Applications" / "Real.AppImage"
        real.write_bytes(b"elf")
        link = self.home / "Applications" / "Link.AppImage"
        link.symlink_to(real)
        e = entry(appimage=str(link), launchers=("foo.desktop",))
        self.assertFalse(useractions.remove_user_appimage(e, self.home))
        self.assertTrue(real.exists())
        self.assertTrue(link.is_symlink())
        self.assertTrue(self.launcher.exists())

    def test_in_home_symlink_launcher_refused(self):
        real = self.home / "real.desktop"
        real.write_text("[Desktop Entry]\n")
        link = self.home / ".local/share/applications/link.desktop"
        link.symlink_to(real)
        e = entry(appimage=str(self.image), launchers=("link.desktop",))
        self.assertFalse(useractions.remove_user_appimage(e, self.home))
        self.assertTrue(real.exists())
        self.assertTrue(link.is_symlink())
        self.assertTrue(self.image.exists())

    def test_symlinked_parent_folder_allowed(self):
        real_dir = self.home / "Real"
        real_dir.mkdir()
        (self.home / "Linked").symlink_to(real_dir)
        image = real_dir / "Bar.AppImage"
        image.write_bytes(b"elf")
        e = entry(appimage=str(self.home / "Linked" / "Bar.AppImage"))
        self.assertTrue(useractions.remove_user_appimage(e, self.home))
        self.assertFalse(image.exists())

    def test_path_without_appimage_suffix_refused(self):
        rc = self.home / ".bashrc"
        rc.write_text("x")
        self.assertFalse(useractions.remove_user_appimage(entry(appimage=str(rc)), self.home))
        self.assertTrue(rc.exists())

    def test_suffix_is_case_insensitive(self):
        image = self.home / "Applications" / "Baz.appimage"
        image.write_bytes(b"elf")
        self.assertTrue(useractions.remove_user_appimage(entry(appimage=str(image)), self.home))

    def test_launcher_id_as_path_refused(self):
        outside = self.out / "foo.desktop"
        outside.write_text("[Desktop Entry]\n")
        for bad in (str(outside), "../../../x.desktop", "foo.txt"):
            with self.subTest(bad=bad):
                e = entry(appimage=str(self.image), launchers=(bad,))
                self.assertFalse(useractions.remove_user_appimage(e, self.home))
                self.assertTrue(self.image.exists())
        self.assertTrue(outside.exists())

    def test_dotdot_path_refused(self):
        outside = self.out / "Foo.AppImage"
        outside.write_bytes(b"elf")
        # a path that really leaves home through ..
        rel = os.path.relpath(outside, self.home / "Applications")
        e = entry(appimage=str(self.home / "Applications" / rel), launchers=())
        self.assertFalse(useractions.remove_user_appimage(e, self.home))
        self.assertTrue(outside.exists())

    def test_directory_or_missing_refused(self):
        d = self.home / "Applications" / "dir.AppImage"
        d.mkdir()
        self.assertFalse(useractions.remove_user_appimage(entry(appimage=str(d)), self.home))
        self.assertFalse(useractions.remove_user_appimage(entry(appimage=str(self.home / "nope")), self.home))
        self.assertFalse(useractions.remove_user_appimage(entry(), self.home))
        self.assertTrue(d.exists())

    def test_home_itself_not_deletable(self):
        self.assertFalse(useractions.remove_user_appimage(entry(appimage=str(self.home)), self.home))


if __name__ == "__main__":
    unittest.main()
