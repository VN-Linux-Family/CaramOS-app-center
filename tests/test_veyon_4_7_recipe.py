"""The Veyon 4.7 recipe: a computer of a lab goes back to Ubuntu's Veyon 4.7.5 and stays there, or back up again."""

from __future__ import annotations

import contextlib
import importlib.machinery
import importlib.util
import io
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).parents[1]
RECIPE = ROOT / "usr/share/caramos-app-center/recipes/veyon-4-7"
_loader = importlib.machinery.SourceFileLoader("veyon_4_7_recipe", str(RECIPE))
recipe = importlib.util.module_from_spec(importlib.util.spec_from_loader(_loader.name, _loader))
_loader.exec_module(recipe)

VERSION = "4.7.5+repack1-1ubuntu5"


class Run:
    """Fake subprocess.run: dpkg-query lists the installed Veyon packages; apt-get installs fail `fails` times."""

    def __init__(self, installed: tuple[str, ...], fails: int = 0) -> None:
        self.installed = installed
        self.fails = fails
        self.calls: list[list[str]] = []

    def __call__(self, args, **_kwargs):
        self.calls.append(list(args))
        if args[0] == "dpkg-query":
            stdout = "".join(f"{name}\tinstalled\n" for name in self.installed)
            stdout += "".join(f"{name}\tnot-installed\n" for name in recipe.PACKAGES if name not in self.installed)
            return type("Done", (), {"returncode": 0, "stdout": stdout})()
        code = 0
        if "install" in args and self.fails:
            self.fails -= 1
            code = 100
        return type("Done", (), {"returncode": code, "stdout": ""})()

    def installs(self) -> list[list[str]]:
        return [call[call.index("install") + 1:] for call in self.calls if call[0] == "apt-get" and "install" in call]


class CatalogTests(unittest.TestCase):
    def test_the_card_says_ubuntu_and_removing_says_back_to_the_new_veyon(self) -> None:
        import os
        import sys
        sys.path.insert(0, str(ROOT / "usr/lib/python3/dist-packages"))
        from caramos_app_center.catalog import load_catalog

        data = ROOT / "usr/share/caramos-app-center"
        with patch.dict(os.environ, {"LANGUAGE": "vi_VN:vi", "LANG": "vi_VN.UTF-8"}):
            app = load_catalog(data / "catalog.json", data / "recipes").app("veyon-4-7")
            self.assertEqual("ubuntu", app.source)
            self.assertIn("về lại Veyon mới (4.11.5)", app.remove_note_text())
        with patch.dict(os.environ, {"LANGUAGE": "en_US:en", "LANG": "en_US.UTF-8"}):
            self.assertIn("goes back to the new Veyon (4.11.5)", app.remove_note_text())
        self.assertIsNotNone(app.warning)


class RecipeTests(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.pin = Path(tmp.name) / "preferences.d/caramos-veyon-4-7.pref"
        patcher = patch.object(recipe, "PIN", self.pin)
        patcher.start()
        self.addCleanup(patcher.stop)

    def run_recipe(self, action: str, run: Run) -> tuple[int, str]:
        out = io.StringIO()
        with patch.object(recipe.subprocess, "run", run), contextlib.redirect_stdout(out):
            code = recipe.main(["veyon-4-7", action])
        return code, out.getvalue()

    def test_the_pin_holds_every_veyon_package_at_ubuntus_4_7_5(self) -> None:
        self.assertEqual(VERSION, recipe.VERSION)
        text = recipe.pin_text()
        self.assertIn("Package: libveyon-core veyon-service veyon-plugins veyon-master veyon-configurator\n", text)
        self.assertIn(f"Pin: version {VERSION}\n", text)
        # Above 1000: apt goes down to it and keeps it there, whatever the CaramOS PPA offers.
        self.assertIn("Pin-Priority: 1001\n", text)
        # The App Center knows the choice was made by this file (catalog.json detect).
        self.assertIn('PIN = Path("/etc/apt/preferences.d/caramos-veyon-4-7.pref")', RECIPE.read_text(encoding="utf-8"))
        self.assertIn('"detect": {"file": "/etc/apt/preferences.d/caramos-veyon-4-7.pref"}',
                      (ROOT / "usr/share/caramos-app-center/catalog.json").read_text(encoding="utf-8"))

    def test_a_teacher_goes_down_with_every_installed_package(self) -> None:
        run = Run(("libveyon-core", "veyon-service", "veyon-plugins", "veyon-master", "veyon-configurator"))
        code, out = self.run_recipe("install", run)
        self.assertEqual(0, code, out)
        self.assertEqual(recipe.pin_text(), self.pin.read_text(encoding="utf-8"))
        self.assertEqual([["-y", "--no-install-recommends", "--allow-downgrades",
                           *(f"{name}={VERSION}" for name in recipe.PACKAGES)]], run.installs())
        self.assertIn("PROGRESS 100", out)

    def test_a_student_goes_down_with_only_what_it_has(self) -> None:
        run = Run(("libveyon-core", "veyon-service", "veyon-plugins"))
        code, _out = self.run_recipe("install", run)
        self.assertEqual(0, code)
        self.assertEqual([f"libveyon-core={VERSION}", f"veyon-service={VERSION}", f"veyon-plugins={VERSION}"],
                         run.installs()[0][3:])

    def test_old_package_lists_are_read_again_once(self) -> None:
        run = Run(("libveyon-core", "veyon-service"), fails=1)
        code, _out = self.run_recipe("install", run)
        self.assertEqual(0, code)
        self.assertIn("update", [call[-1] for call in run.calls if call[0] == "apt-get"])
        self.assertEqual(2, len(run.installs()))
        self.assertTrue(self.pin.is_file())

    def test_a_failed_install_takes_the_pin_away(self) -> None:
        run = Run(("libveyon-core", "veyon-service"), fails=2)
        code, out = self.run_recipe("install", run)
        self.assertEqual(1, code)
        self.assertFalse(self.pin.exists())
        self.assertTrue(out.strip().splitlines()[-1].startswith("Veyon 4.7 could not be installed: apt-get could not"))

    def test_a_computer_without_veyon_gets_the_pin_for_phong_may(self) -> None:
        run = Run(())
        code, out = self.run_recipe("install", run)
        self.assertEqual(0, code)
        self.assertTrue(self.pin.is_file())
        self.assertEqual([], run.installs())
        self.assertIn("Phòng máy will set it up with Veyon 4.7.5", out)

    def test_remove_takes_the_pin_away_and_goes_back_up(self) -> None:
        self.pin.parent.mkdir(parents=True)
        self.pin.write_text(recipe.pin_text(), encoding="utf-8")
        run = Run(("libveyon-core", "veyon-service", "veyon-plugins"))
        code, out = self.run_recipe("remove", run)
        self.assertEqual(0, code, out)
        self.assertFalse(self.pin.exists())
        # No version: apt takes the newest it has, 4.11.5 from the CaramOS PPA.
        self.assertEqual([["-y", "--no-install-recommends", "libveyon-core", "veyon-service", "veyon-plugins"]],
                         run.installs())

    def test_usage(self) -> None:
        with contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(2, recipe.main(["veyon-4-7"]))
            self.assertEqual(2, recipe.main(["veyon-4-7", "purge"]))


if __name__ == "__main__":
    unittest.main()
