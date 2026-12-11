"""The Desktop copy of the App Center's launcher gets the App Center's icon (desktop_launcher.refresh)."""

from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from caramos_app_center import desktop_launcher
from caramos_app_center.ui import app

OLD = """[Desktop Entry]
Type=Application
Name=CaramOS App Center
Name[vi]=App Center CaramOS
Exec=/usr/bin/caramos-app-center
Icon=caramos-logo
Terminal=false
"""


class RefreshTests(unittest.TestCase):
    def setUp(self) -> None:
        self.home = Path(tempfile.mkdtemp())
        self.addCleanup(lambda: __import__("shutil").rmtree(self.home))

    def put(self, text: str, folder: str = "Desktop", mode: int = 0o755) -> Path:
        path = self.home / folder / desktop_launcher.LAUNCHER
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
        os.chmod(path, mode)
        return path

    def test_the_old_copy_gets_the_new_icon_and_stays_executable(self) -> None:
        path = self.put(OLD)
        self.assertTrue(desktop_launcher.refresh(self.home))
        self.assertEqual(OLD.replace("Icon=caramos-logo", "Icon=caramos-app-center"), path.read_text())
        self.assertEqual(0o755, path.stat().st_mode & 0o777)
        self.assertEqual([desktop_launcher.LAUNCHER], os.listdir(path.parent))
        self.assertFalse(desktop_launcher.refresh(self.home))   # once

    def test_a_localized_desktop_folder(self) -> None:
        (self.home / ".config").mkdir()
        (self.home / ".config/user-dirs.dirs").write_text('XDG_DESKTOP_DIR="$HOME/Màn hình nền"\n', encoding="utf-8")
        path = self.put(OLD, folder="Màn hình nền")
        self.assertTrue(desktop_launcher.refresh(self.home))
        self.assertIn("Icon=caramos-app-center\n", path.read_text())

    def test_an_icon_the_person_chose_is_kept(self) -> None:
        path = self.put(OLD.replace("Icon=caramos-logo", "Icon=applications-other"))
        self.assertFalse(desktop_launcher.refresh(self.home))
        self.assertIn("Icon=applications-other\n", path.read_text())

    def test_another_launcher_with_the_name_is_kept(self) -> None:
        path = self.put(OLD.replace("Exec=/usr/bin/caramos-app-center", "Exec=/usr/bin/something-else"))
        self.assertFalse(desktop_launcher.refresh(self.home))
        self.assertIn("Icon=caramos-logo\n", path.read_text())

    def test_no_launcher_a_link_or_a_folder_that_cannot_be_written(self) -> None:
        self.assertFalse(desktop_launcher.refresh(self.home))
        target = self.home / "elsewhere.desktop"
        target.write_text(OLD, encoding="utf-8")
        (self.home / "Desktop").mkdir()
        (self.home / "Desktop" / desktop_launcher.LAUNCHER).symlink_to(target)
        self.assertFalse(desktop_launcher.refresh(self.home))
        self.assertEqual(OLD, target.read_text())
        (self.home / "Desktop" / desktop_launcher.LAUNCHER).unlink()
        path = self.put(OLD)
        os.chmod(path.parent, 0o555)
        self.addCleanup(os.chmod, path.parent, 0o755)
        if os.access(path.parent, os.W_OK):
            self.skipTest("running as root: every folder can be written")
        self.assertFalse(desktop_launcher.refresh(self.home))
        self.assertEqual(OLD, path.read_text())

    def test_the_login_autostart_refreshes_before_deciding_on_the_picker(self) -> None:
        with mock.patch.object(app.desktop_launcher, "refresh") as refresh, \
                mock.patch.object(app, "_repair_autostart") as repair, \
                mock.patch.object(app.firstrun, "should_run", return_value=False):
            self.assertEqual(0, app.main(["--first-run"]))
        refresh.assert_called_once_with()
        repair.assert_called_once_with()
        with mock.patch.object(app.desktop_launcher, "refresh") as refresh, \
                mock.patch.object(app, "_repair_autostart") as repair, \
                mock.patch.object(app, "load_catalog", side_effect=app.CatalogError("x")):
            self.assertEqual(1, app.main([]))
        refresh.assert_not_called()
        repair.assert_not_called()

    def test_the_login_repair_works_in_this_accounts_autostart_folder(self) -> None:
        folder = self.home / "config" / "autostart"
        folder.mkdir(parents=True)
        old = ("[Desktop Entry]\nType=Application\nName=Flameshot\nExec=flameshot\nHidden=true\n"
               "X-GNOME-Autostart-enabled=false\nX-CaramOS-App-Center-Override=true\n")
        (folder / "flameshot.desktop").write_text(old, encoding="utf-8")
        for desktop, hidden in (("XFCE", "Hidden=true"), ("X-Cinnamon", "Hidden=false")):
            with self.subTest(desktop), mock.patch.dict(os.environ, {"XDG_CONFIG_HOME": str(self.home / "config"),
                                                                      "XDG_CURRENT_DESKTOP": desktop}):
                app._repair_autostart(self.home / "no-system-autostart")
                self.assertIn(hidden, (folder / "flameshot.desktop").read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main()
