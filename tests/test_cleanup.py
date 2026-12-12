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
                                self.archives)
        self.assertEqual(Cleanup(2, 150, 30, 75, [], [Leftover("org.gimp.GIMP",
                                                                 str(self.home / ".var/app/org.gimp.GIMP"), 40)]),
                         found)
        self.assertEqual(150 + 30 + 75 + 40, found.total)

    def test_nothing_there(self) -> None:
        self.assertEqual(Cleanup(), cleanup.measure(self.home, lambda args: "", self.archives))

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

    def test_a_dialog_left_open_over_a_new_measure_removes_nothing(self) -> None:
        view = self.view(Cleanup(0, 0, 0, 0, [("libfoo1", 1024)], []))
        view.found = Cleanup()
        view._remove_parts(["libfoo1"])
        self.assertEqual([], self.jobs)

    def test_nothing_to_clean(self) -> None:
        view = self.view(Cleanup())
        labels = [label.get_label() for label in self.widgets(view, self.Gtk.Label)]
        self.assertIn("Nothing to clean up", labels)
        self.assertNotIn("Data of removed apps", labels)


if __name__ == "__main__":
    unittest.main()
