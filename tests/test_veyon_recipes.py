"""Veyon for Phòng máy, the new version (4.11) or the old one (4.7): a computer moves to the one its teacher picks in
the App Center (recipes veyon-4-11 and veyon-4-7, recipes/lib/veyon_versions.py)."""

from __future__ import annotations

import contextlib
import io
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).parents[1]
DATA = ROOT / "usr/share/caramos-app-center"
sys.path.insert(0, str(DATA / "recipes/lib"))
sys.path.insert(0, str(ROOT / "usr/lib/python3/dist-packages"))

import veyon_versions as recipe  # noqa: E402
from caramos_app_center.catalog import load_catalog  # noqa: E402
from caramos_app_center.detect import is_installed  # noqa: E402

OLD = "4.7.5+repack1-1ubuntu5"
ALL = ("libveyon-core", "veyon-service", "veyon-plugins", "veyon-master", "veyon-configurator")
STUDENT = ("libveyon-core", "veyon-service", "veyon-plugins")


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
            return subprocess.CompletedProcess(args, 0, stdout, "")
        code = 0
        if "install" in args and self.fails:
            self.fails -= 1
            code = 100
        return subprocess.CompletedProcess(args, code, "", "")

    def apt(self, verb: str) -> list[list[str]]:
        return [call[call.index(verb) + 1:] for call in self.calls if call[0] == "apt-get" and verb in call]


class RecipeTests(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.pin = Path(tmp.name) / "preferences.d/caramos-veyon-4-7.pref"
        patcher = patch.object(recipe, "PIN", self.pin)
        patcher.start()
        self.addCleanup(patcher.stop)

    def run_recipe(self, version: str, action: str, run: Run) -> tuple[int, str]:
        out = io.StringIO()
        with patch.object(recipe.subprocess, "run", run), contextlib.redirect_stdout(out):
            code = recipe.main([f"veyon-{version}", action], version)
        return code, out.getvalue()

    def pinned(self) -> None:
        self.pin.parent.mkdir(parents=True, exist_ok=True)
        self.pin.write_text(recipe.pin_text(), encoding="utf-8")

    def test_the_pin_holds_every_veyon_package_at_ubuntus_4_7_5(self) -> None:
        text = recipe.pin_text()
        self.assertIn(f"Package: {' '.join(ALL)}\n", text)
        self.assertIn(f"Pin: version {OLD}\n", text)
        # Above 1000: apt goes down to it and keeps it there, whatever the CaramOS PPA offers.
        self.assertIn("Pin-Priority: 1001\n", text)
        self.assertEqual(OLD, recipe.OLD)
        source = (DATA / "recipes/lib/veyon_versions.py").read_text(encoding="utf-8")
        self.assertIn('PIN = Path("/etc/apt/preferences.d/caramos-veyon-4-7.pref")', source)

    def test_old_a_teacher_goes_down_with_every_package(self) -> None:
        run = Run(ALL)
        code, out = self.run_recipe("4.7", "install", run)
        self.assertEqual(0, code, out)
        self.assertEqual(recipe.pin_text(), self.pin.read_text(encoding="utf-8"))
        self.assertEqual([["-y", "--no-install-recommends", "--allow-downgrades", *(f"{p}={OLD}" for p in ALL)]],
                         run.apt("install"))

    def test_old_a_student_goes_down_with_only_what_it_has(self) -> None:
        run = Run(STUDENT)
        self.assertEqual(0, self.run_recipe("4.7", "install", run)[0])
        self.assertEqual([f"{p}={OLD}" for p in STUDENT], run.apt("install")[0][3:])

    def test_old_on_a_computer_without_veyon_installs_all_of_it(self) -> None:
        run = Run(())
        self.assertEqual(0, self.run_recipe("4.7", "install", run)[0])
        self.assertEqual([f"{p}={OLD}" for p in ALL], run.apt("install")[0][3:])
        self.assertTrue(self.pin.is_file())

    def test_old_lists_are_read_again_once(self) -> None:
        run = Run(STUDENT, fails=1)
        self.assertEqual(0, self.run_recipe("4.7", "install", run)[0])
        self.assertIn("update", [call[-1] for call in run.calls if call[0] == "apt-get"])
        self.assertEqual(2, len(run.apt("install")))

    def test_old_failed_takes_the_new_pin_away(self) -> None:
        run = Run(STUDENT, fails=2)
        code, out = self.run_recipe("4.7", "install", run)
        self.assertEqual(1, code)
        self.assertFalse(self.pin.exists())
        self.assertTrue(out.strip().splitlines()[-1].startswith("Veyon 4.7 could not be installed: apt-get could not"))

    def test_new_takes_the_pin_away_and_goes_up(self) -> None:
        self.pinned()
        run = Run(STUDENT)
        code, out = self.run_recipe("4.11", "install", run)
        self.assertEqual(0, code, out)
        self.assertFalse(self.pin.exists())
        # No version: apt takes the newest it has, 4.11.5 from the CaramOS PPA.
        self.assertEqual([["-y", "--no-install-recommends", *STUDENT]], run.apt("install"))

    def test_new_failed_puts_the_pin_back(self) -> None:
        self.pinned()
        run = Run(STUDENT, fails=2)
        self.assertEqual(1, self.run_recipe("4.11", "install", run)[0])
        self.assertEqual(recipe.pin_text(), self.pin.read_text(encoding="utf-8"))

    def test_new_on_a_computer_without_veyon_installs_all_of_it(self) -> None:
        run = Run(())
        self.assertEqual(0, self.run_recipe("4.11", "install", run)[0])
        self.assertEqual([["-y", "--no-install-recommends", *ALL]], run.apt("install"))

    def test_remove_takes_veyon_and_the_pin_away(self) -> None:
        for version in ("4.7", "4.11"):
            self.pinned()
            run = Run(STUDENT)
            code, out = self.run_recipe(version, "remove", run)
            self.assertEqual(0, code, out)
            self.assertFalse(self.pin.exists())
            self.assertEqual([["-y", *STUDENT]], run.apt("remove"))

    def test_the_two_recipes_and_usage(self) -> None:
        for name, constant in (("veyon-4-7", "OLD_NAME"), ("veyon-4-11", "NEW")):
            script = DATA / "recipes" / name
            self.assertTrue(os.access(script, os.X_OK), name)
            source = script.read_text(encoding="utf-8")
            self.assertTrue(source.startswith("#!/usr/bin/python3 -I\n"))
            self.assertIn(f"veyon_versions.main(sys.argv, veyon_versions.{constant})", source)
        result = subprocess.run([sys.executable, "-I", str(DATA / "recipes/veyon-4-11"), "purge"], capture_output=True)
        self.assertEqual(2, result.returncode)
        with contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(2, recipe.main(["veyon-4-7"], "4.7"))


class CatalogTests(unittest.TestCase):
    def catalog(self, language: str):
        environ = {"LANGUAGE": "vi_VN:vi", "LANG": "vi_VN.UTF-8"} if language == "vi" else \
            {"LANGUAGE": "en_US:en", "LANG": "en_US.UTF-8"}
        with patch.dict(os.environ, environ):
            return load_catalog(DATA / "catalog.json", DATA / "recipes", codename="noble")

    def test_two_versions_side_by_side(self) -> None:
        vi, en = self.catalog("vi"), self.catalog("en")
        self.assertEqual(("Veyon 4.11 (bản mới)", "Veyon 4.7 (bản cũ)"),
                         (vi.app("veyon-4-11").name, vi.app("veyon-4-7").name))
        self.assertEqual(("Veyon 4.11 (new)", "Veyon 4.7 (older)"), (en.app("veyon-4-11").name, en.app("veyon-4-7").name))
        education = next(step for step in vi.steps if step.id == "education")
        self.assertEqual(["veyon-4-11", "veyon-4-7"], [a for a in education.apps if a.startswith("veyon")])
        self.assertEqual(("caramos-package", "ubuntu"), (vi.app("veyon-4-11").source, vi.app("veyon-4-7").source))
        self.assertIsNone(vi.app("veyon-4-11").warning, "moving to the new version asks nothing")
        self.assertIsNotNone(vi.app("veyon-4-7").warning)
        with patch.dict(os.environ, {"LANGUAGE": "vi_VN:vi"}):
            self.assertIn("cài bản kia", vi.app("veyon-4-7").remove_note_text())

    def test_the_old_version_is_offered_where_ubuntu_has_it(self) -> None:
        """OLD is in noble's archive only. Ubuntu 26.04 has Veyon 4.9.7: there the pin would hold nothing."""

        both = ["veyon-4-11", "veyon-4-7"]
        for codename, there in (("noble", both), ("resolute", both[:1]), ("", both)):
            with self.subTest(codename):
                loaded = load_catalog(DATA / "catalog.json", DATA / "recipes", codename=codename)
                self.assertEqual(there, [app_id for app_id in loaded.apps if app_id in both])
                self.assertEqual(there, [app_id for step in loaded.steps for app_id in step.apps if app_id in both])

    def test_the_one_in_use_shows_as_installed(self) -> None:
        catalog = self.catalog("vi")
        with tempfile.TemporaryDirectory() as tmp:
            pin = Path(tmp) / "caramos-veyon-4-7.pref"

            def installed(app_id: str, debs: set[str]) -> bool:
                app = catalog.app(app_id)
                detect = {key: (str(pin) if "file" in key else value) for key, value in app.detect.items()}
                return is_installed(app.__class__(**{**app.__dict__, "detect": detect}), set(), debs, "")

            lab = {"veyon-service"}
            self.assertEqual((True, False), (installed("veyon-4-11", lab), installed("veyon-4-7", lab)))
            pin.write_text(recipe.pin_text(), encoding="utf-8")
            self.assertEqual((False, True), (installed("veyon-4-11", lab), installed("veyon-4-7", lab)))
            self.assertEqual((False, False), (installed("veyon-4-11", set()), installed("veyon-4-7", set())))


if __name__ == "__main__":
    unittest.main()
