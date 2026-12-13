"""The Cleanup page: what cleanup.py measures and cleans (no GTK), and the page (ui/cleanup.py; GTK tests skip without a
display and assert the English msgids)."""

from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from caramos_app_center import cleanup
from caramos_app_center.cleanup import Cleanup, Leftover
from test_search_view import NEEDS_DISPLAY, GtkCase

SIM = """NOTE: This is only a simulation!
Reading package lists...
The following packages will be REMOVED:
  linux-image-6.8.0-31-generic libfoo1
Remv linux-image-6.8.0-31-generic [6.8.0-31.31]
Remv libfoo1:i386 [1.0-1]
"""


def write(path: Path, size: int) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"x" * size)


class MeasureTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.home = Path(self.tmp.name) / "home"
        self.archives = Path(self.tmp.name) / "archives"

    def test_autoremove_list_and_sizes(self) -> None:
        self.assertEqual(["linux-image-6.8.0-31-generic", "libfoo1:i386"], cleanup.parse_autoremove(SIM))
        self.assertEqual({"a": 2048, "b": 0, "libparted2t64:amd64": 1024, "libparted2t64": 1024},
                         cleanup.parse_sizes("a\t2\nb\t0\nbad\n\tx\nlibparted2t64:amd64\t1\n"))
        commands = []

        def run(args):
            commands.append(args)
            return SIM if "autoremove" in args else "linux-image-6.8.0-31-generic\t20480\nlibfoo1:i386\t10\n"

        self.assertEqual([("linux-image-6.8.0-31-generic", 20480 * 1024), ("libfoo1:i386", 10240)],
                         cleanup.autoremovable(run))
        self.assertEqual(["apt-get", "-s"], commands[0][:2])   # a simulation, no root
        native = cleanup.autoremovable(lambda args: "Remv libparted2t64 [3.6]\n" if "autoremove" in args
                                       else "libparted2t64:amd64\t100\n")
        self.assertEqual([("libparted2t64", 102400)], native)
        self.assertEqual([], cleanup.autoremovable(lambda args: ""))

    def test_trash_thumbnails_cache_and_leftovers(self) -> None:
        write(self.home / ".local/share/Trash/files/a.txt", 100)
        write(self.home / ".local/share/Trash/files/dir/b.txt", 50)
        write(self.home / ".cache/thumbnails/large/x.png", 30)
        write(self.archives / "vlc_3.0_amd64.deb", 70)
        write(self.archives / "partial/gimp_2.10_amd64.deb", 5)
        write(self.archives / "lock", 1)
        write(self.home / ".var/app/org.gimp.GIMP/config/x", 40)          # removed: left over
        write(self.home / ".var/app/org.videolan.VLC/config/x", 40)       # still installed
        (self.home / ".var/app/org.empty.App").mkdir(parents=True)          # nothing in it
        found = cleanup.measure(self.home, lambda args: "org.videolan.VLC\n" if args[0] == "flatpak" else "",
                                self.archives, unused=lambda: [])
        self.assertEqual(Cleanup(2, 150, 30, 75, [], [Leftover("org.gimp.GIMP",
                                                                 str(self.home / ".var/app/org.gimp.GIMP"), 40)]),
                         found)
        self.assertEqual(150 + 30 + 75 + 40, found.total)

    def test_nothing_there(self) -> None:
        self.assertEqual(Cleanup(), cleanup.measure(self.home, lambda args: "", self.archives, unused=lambda: []))

    def test_flatpak_runtimes_nothing_uses_are_measured(self) -> None:
        # Round 2 (13/12): after RustDesk, the only Flathub app, went, 1.7 GB of its runtimes stayed and Cleanup said
        # "About 35 MB can be freed".
        runtimes = [("runtime/org.freedesktop.Platform/x86_64/26.08", 724 * 1024 * 1024),
                    ("runtime/org.freedesktop.Platform.GL.default/x86_64/26.08", 470 * 1024 * 1024)]
        found = cleanup.measure(self.home, lambda args: "", self.archives, unused=lambda: runtimes)
        self.assertEqual(runtimes, found.runtimes)
        self.assertEqual(1194 * 1024 * 1024, found.runtimes_bytes)
        self.assertEqual(found.runtimes_bytes, found.total)

    def test_a_link_is_not_followed(self) -> None:
        write(Path(self.tmp.name) / "big/file", 1000)
        (self.home / ".cache").mkdir(parents=True)
        os.symlink(Path(self.tmp.name) / "big", self.home / ".cache/thumbnails")
        self.assertEqual(0, cleanup.folder_bytes(self.home / ".cache/thumbnails"))

    def test_only_a_folder_of_app_data_goes_to_the_trash(self) -> None:
        with patch.object(cleanup.subprocess, "run") as run:
            with self.assertRaises(ValueError):
                cleanup.trash_leftover(Leftover("x", str(self.home / "Documents"), 1), self.home)
            run.assert_not_called()
            cleanup.trash_leftover(Leftover("org.gimp.GIMP", str(self.home / ".var/app/org.gimp.GIMP"), 1), self.home)
            self.assertEqual(["gio", "trash", "--", str(self.home / ".var/app/org.gimp.GIMP")], run.call_args[0][0])

    def test_thumbnails_go_and_nothing_else(self) -> None:
        write(self.home / ".cache/thumbnails/large/x.png", 30)
        write(self.home / ".cache/other/keep", 1)
        cleanup.clear_thumbnails(self.home)
        self.assertFalse((self.home / ".cache/thumbnails").exists())
        self.assertTrue((self.home / ".cache/other/keep").exists())


class FakeRef:
    def __init__(self, ref: str, size: int = 0, runtime: str = "") -> None:
        self.ref, self.size, self.runtime = ref, size, runtime

    def format_ref(self) -> str:
        return self.ref

    def get_installed_size(self) -> int:
        return self.size

    def load_metadata(self, _cancellable):
        data = f"[Application]\nname=x\nruntime={self.runtime}\n".encode()
        return type("Bytes", (), {"get_data": lambda _self: data})()


class FakeInstallation:
    def __init__(self, unused=(), apps=(), fail: bool = False) -> None:
        self.unused, self.apps, self.fail = list(unused), list(apps), fail

    def list_unused_refs(self, _arch, _cancellable):
        if self.fail:
            raise RuntimeError("no flatpak")
        return self.unused

    def list_installed_refs_by_kind(self, _kind, _cancellable):
        return self.apps


class UnusedRuntimeTests(unittest.TestCase):
    PLATFORM = "runtime/org.freedesktop.Platform/x86_64/26.08"
    GL = "runtime/org.freedesktop.Platform.GL.default/x86_64/26.08"
    GNOME = "runtime/org.gnome.Platform/x86_64/48"

    def test_the_system_runtimes_nothing_uses_biggest_first(self) -> None:
        from caramos_app_center import flatpak_ops

        system = FakeInstallation([FakeRef(self.GL, 470), FakeRef(self.PLATFORM, 724), FakeRef("app/x.y.Z/x86_64/stable", 9)])
        self.assertEqual([(self.PLATFORM, 724), (self.GL, 470)],
                         flatpak_ops.unused_runtimes(system=system, user=FakeInstallation()))

    def test_runtimes_an_app_of_the_account_runs_on_stay(self) -> None:
        # The helper runs as root and does not see the account's own Flatpak apps.
        from caramos_app_center import flatpak_ops

        system = FakeInstallation([FakeRef(self.PLATFORM, 724), FakeRef(self.GL, 470), FakeRef(self.GNOME, 900)])
        user = FakeInstallation(apps=[FakeRef("app/org.gimp.GIMP/x86_64/stable", runtime="org.freedesktop.Platform/x86_64/26.08")])
        self.assertEqual([(self.GNOME, 900)], flatpak_ops.unused_runtimes(system=system, user=user))

    def test_as_root_the_apps_of_every_account_keep_their_runtimes(self) -> None:
        from caramos_app_center import flatpak_ops

        system = FakeInstallation([FakeRef(self.PLATFORM, 724), FakeRef(self.GNOME, 900)])
        accounts = [FakeInstallation(), FakeInstallation(apps=[FakeRef("app/org.gnome.Maps/x86_64/stable",
                                                                           runtime="org.gnome.Platform/x86_64/48")])]
        fake_flatpak = type("Flatpak", (), {"RefKind": type("RefKind", (), {"APP": 0})})
        with patch.object(flatpak_ops, "_account_installations", return_value=accounts) as found, \
                patch.object(flatpak_ops, "_load_flatpak", return_value=(fake_flatpak, None)):
            self.assertEqual([(self.PLATFORM, 724)], flatpak_ops.unused_runtimes(system=system, every_account=True))
        found.assert_called_once()

    def test_every_account_folder_is_found(self) -> None:
        from caramos_app_center import flatpak_ops

        with tempfile.TemporaryDirectory() as tmp:
            homes = {name: Path(tmp, name) for name in ("root", "a", "b", "daemon")}
            for name in ("root", "a", "daemon"):
                (homes[name] / ".local/share/flatpak").mkdir(parents=True)
            entry = lambda uid, name: type("Pw", (), {"pw_uid": uid, "pw_dir": str(homes[name])})()
            found = flatpak_ops.account_installation_dirs(
                lambda: [entry(0, "root"), entry(1000, "a"), entry(1001, "b"), entry(1, "daemon"), entry(1002, "a")])
        self.assertEqual([homes["root"] / ".local/share/flatpak", homes["a"] / ".local/share/flatpak"], found)

    def test_nothing_without_libflatpak_or_when_it_fails(self) -> None:
        from caramos_app_center import flatpak_ops

        self.assertEqual([], flatpak_ops.unused_runtimes(system=FakeInstallation(fail=True), user=FakeInstallation()))
        with patch.object(flatpak_ops, "_load_flatpak", return_value=(None, None)):
            self.assertEqual([], flatpak_ops.unused_runtimes())

    def test_a_runtime_ref_is_checked(self) -> None:
        from caramos_app_center import flatpak_ops

        self.assertTrue(flatpak_ops.is_runtime_ref(self.PLATFORM))
        self.assertTrue(flatpak_ops.is_runtime_ref("runtime/org.freedesktop.Platform.GL.default/x86_64/26.08-extra"))
        for bad in ("app/org.gimp.GIMP/x86_64/stable", "runtime/../x86_64/1", "runtime/a b/x86_64/1", "-runtime/x/y/z",
                    "runtime/org.x/x86_64", "runtime/org.x/x86_64/1/2", "", 5):
            with self.subTest(bad=bad):
                self.assertFalse(flatpak_ops.is_runtime_ref(bad))


FOUND = Cleanup(3, 300 * 1024 * 1024, 40 * 1024 * 1024, 0,
                [("linux-image-6.8.0-31-generic", 400 * 1024 * 1024), ("libfoo1", 1024 * 1024)],
                [Leftover("org.gimp.GIMP", "/home/a/.var/app/org.gimp.GIMP", 90 * 1024 * 1024)])


@NEEDS_DISPLAY
class CleanupViewTests(GtkCase):
    def view(self, found=FOUND):
        from caramos_app_center.ui import cleanup as page

        self.jobs, self.toasts, self.own = [], [], []

        def run_job(steps, title, on_done):
            self.jobs.append((steps, title))
            on_done(True)
            return True

        # Measured at once, in the test's thread.
        with patch.object(page, "background", lambda work, done: done(work(), None)):
            view = page.CleanupView(run_job=run_job, on_toast=self.toasts.append, measure=lambda: found)
        self.page = page
        return view

    def rows(self, view) -> dict[str, object]:
        return {row.get_title(): row for row in self.widgets(view, self.Adw.PreferencesRow)}

    def button(self, row, text):
        return next(b for b in self.widgets(row, self.Gtk.Button) if b.get_label() == text)

    def test_what_can_go_and_how_much(self) -> None:
        view = self.view()
        labels = [label.get_label() for label in self.widgets(view, self.Gtk.Label)]
        self.assertIn("About 831 MB can be freed", labels)
        rows = self.rows(view)
        for title in ("Trash", "Thumbnails", "Parts nothing uses any more", "Downloaded install files", "GIMP",
                      "linux-image-6.8.0-31-generic"):
            self.assertIn(title, rows)
        self.assertEqual("3 items", rows["Trash"].get_subtitle())
        self.assertFalse(self.button(rows["Downloaded install files"], "Delete").get_sensitive())   # empty

    def test_left_data_is_named_as_the_app_is(self) -> None:
        # Owner check 13/12: Notion's row said "notion". The catalog's name, else the id's last word with a capital.
        from caramos_app_center import cleanup

        names = {"com.notion.app.desktop.notion": "Notion"}
        self.assertEqual("Notion", cleanup.leftover_name("com.notion.app.desktop.notion", names))
        self.assertEqual("Telegram", cleanup.leftover_name("org.telegram.desktop", {}))
        self.assertEqual("GIMP", cleanup.leftover_name("org.gimp.GIMP", {}))
        self.assertEqual("Krita", cleanup.leftover_name("org.kde.krita", {}))
        self.assertEqual("Zoom", cleanup.leftover_name("us.zoom.Zoom", {}))

    def test_packages_and_downloads_go_through_the_helper(self) -> None:
        view = self.view(Cleanup(0, 0, 0, 5000, [("libfoo1", 1024)], []))
        with patch.object(self.page, "background", lambda work, done: done(work(), None)):
            view.clean_apt_cache()
            asked = []
            with patch.object(view, "_ask", lambda heading, body, verb, then: (asked.append(heading), then())):
                view.ask_autoremove()
        self.assertEqual(["Remove 1 part nothing uses?"], asked)
        self.assertEqual([[("apt-clean", [])], [("pkg-remove", ["libfoo1"])]], [steps for steps, _ in self.jobs])

    def test_flatpak_runtimes_nothing_uses_are_listed_and_removed_through_the_helper(self) -> None:
        refs = [("runtime/org.freedesktop.Platform/x86_64/26.08", 700 * 1024 * 1024),
                ("runtime/org.freedesktop.Platform.GL.default/x86_64/26.08-extra", 400 * 1024 * 1024)]
        view = self.view(Cleanup(runtimes=refs))
        rows = self.rows(view)
        row = rows["Flathub parts nothing uses any more"]
        self.assertTrue(row.get_subtitle().startswith("2 parts. "))
        self.assertIn("org.freedesktop.Platform 26.08", rows)
        self.assertIn("org.freedesktop.Platform.GL.default 26.08-extra", rows)
        labels = [label.get_label() for label in self.widgets(view, self.Gtk.Label)]
        self.assertIn("About 1.1 GB can be freed", labels)
        asked = []
        with patch.object(view, "_ask", lambda heading, body, verb, then: (asked.append(heading), then())):
            view.ask_remove_runtimes()
        self.assertEqual(["Remove 2 Flathub parts no app uses any more?"], asked)
        self.assertEqual([[("flatpak-unused", [ref for ref, _size in refs])]], [steps for steps, _ in self.jobs])
        view.found = Cleanup()
        view._remove_runtimes([ref for ref, _size in refs])   # a dialog left open over a new measure
        self.assertEqual(1, len(self.jobs))

    def test_without_unused_runtimes_there_is_no_row_for_them(self) -> None:
        self.assertNotIn("Flathub parts nothing uses any more", self.rows(self.view()))

    def test_a_dialog_left_open_over_a_new_measure_removes_nothing(self) -> None:
        view = self.view(Cleanup(0, 0, 0, 0, [("libfoo1", 1024)], []))
        view.found = Cleanup()
        view._remove_parts(["libfoo1"])
        self.assertEqual([], self.jobs)

    def test_after_cleaning_the_page_waits_greyed_for_the_new_sizes(self) -> None:
        """VM 13/12: "Done." came 10 to 20 s before the new sizes; meanwhile the page showed the Flathub parts just
        removed, and their Remove still worked."""

        refs = [("runtime/org.freedesktop.Platform.GL.default/x86_64/25.08", 441 * 1024 * 1024)]
        found = [Cleanup(runtimes=refs)]
        view = self.view()
        view._measure = lambda: found[0]
        measures = []
        with patch.object(self.page, "background", lambda work, done: measures.append((work, done))):
            view.refresh()   # the section opened again: what it shows stays usable while it is measured
            self.assertTrue(view.body.get_sensitive())
            measures.pop()[1](found[0], None)
            with patch.object(view, "_ask", lambda heading, body, verb, then: then()):
                view.ask_remove_runtimes()
            self.assertEqual(["Done."], self.toasts)
            self.assertFalse(view.body.get_sensitive())
            found[0] = Cleanup()
            work, done = measures.pop()
            done(work(), None)
        self.assertTrue(view.body.get_sensitive())
        self.assertNotIn("Flathub parts nothing uses any more", self.rows(view))

    def test_a_measure_from_before_the_cleaning_is_not_shown(self) -> None:
        view = self.view(Cleanup(0, 0, 0, 5000, [], []))
        measures = []
        with patch.object(self.page, "background", lambda work, done: measures.append((work, done))):
            view.refresh()   # running when the cleaning ends
            view.refresh(cleaned=True)
            self.assertEqual(1, len(measures))
            measures.pop()[1](Cleanup(0, 0, 0, 5000, [], []), None)   # from before: one more measure
            self.assertFalse(view.body.get_sensitive())
            self.assertEqual(1, len(measures))
            measures.pop()[1](Cleanup(), None)
        self.assertTrue(view.body.get_sensitive())
        labels = [label.get_label() for label in self.widgets(view, self.Gtk.Label)]
        self.assertIn("Nothing to clean up", labels)

    def test_nothing_to_clean(self) -> None:
        view = self.view(Cleanup())
        labels = [label.get_label() for label in self.widgets(view, self.Gtk.Label)]
        self.assertIn("Nothing to clean up", labels)
        self.assertNotIn("Data of removed apps", labels)


if __name__ == "__main__":
    unittest.main()
