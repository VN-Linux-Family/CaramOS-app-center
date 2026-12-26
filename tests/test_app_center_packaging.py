"""Packaging checks for the App Center: installed paths, polkit, launchers, recipes and the ISO flag."""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

from caramos_app_center import runner

ROOT = Path(__file__).parents[1]
RECIPES = ROOT / "usr/share/caramos-app-center/recipes"


class PackagingTests(unittest.TestCase):
    def test_debian_install_ships_every_app_center_path(self) -> None:
        install = (ROOT / "debian/install").read_text(encoding="utf-8")
        for line in (
            "usr/bin/caramos-app-center usr/bin/",
            "usr/lib/caramos-app-center usr/lib/",
            "usr/lib/python3/dist-packages/caramos_app_center usr/lib/python3/dist-packages/",
            "usr/share/caramos-app-center usr/share/",
            "usr/share/applications/caramos-app-center.desktop usr/share/applications/",
            "usr/share/polkit-1/actions/net.vietnamlinuxfamily.caramos-app-center.policy usr/share/polkit-1/actions/",
            "usr/share/locale usr/share/",
            "etc/xdg/autostart/caramos-app-center-first-run.desktop etc/xdg/autostart/",
        ):
            self.assertIn(line, install)

    def test_runtime_dependencies(self) -> None:
        control = (ROOT / "debian/control").read_text(encoding="utf-8")
        # libnotify-bin: notify-send, for the answers to "Ask for an app" at login (app_requests.py).
        for package in ("gir1.2-gtk-4.0", "gir1.2-adw-1", "gir1.2-flatpak-1.0", "flatpak", "curl", "gnupg", "pkexec",
                        "libnotify-bin"):
            self.assertRegex(control, rf"(?m)^ {re.escape(package)},?$")
        # python3-apt ships apt_pkg, which the scan reads apt's cache with (aptview.py): a dependency while a module
        # imports it.
        package = ROOT / "usr/lib/python3/dist-packages/caramos_app_center"
        pattern = re.compile(r"(?m)^\s*(import apt(_pkg)?\b|from apt(_pkg)? import)")
        imports_apt = [path.name for path in sorted(package.rglob("*.py"))
                       if pattern.search(path.read_text(encoding="utf-8"))]
        self.assertEqual(bool(imports_apt), bool(re.search(r"(?m)^ python3-apt,?$", control)), imports_apt)

    def test_polkit_action_points_at_the_helper(self) -> None:
        policy = (ROOT / "usr/share/polkit-1/actions/net.vietnamlinuxfamily.caramos-app-center.policy").read_text(encoding="utf-8")
        self.assertIn(f'<annotate key="org.freedesktop.policykit.exec.path">{runner.HELPER_PATH}</annotate>', policy)
        self.assertIn("<allow_active>auth_admin_keep</allow_active>", policy)
        helper = ROOT / runner.HELPER_PATH.lstrip("/")
        self.assertTrue(helper.is_file() and os.access(helper, os.X_OK))
        self.assertTrue(helper.read_text(encoding="utf-8").startswith("#!/usr/bin/python3 -I\n"))

    def test_the_menu_entry_of_dropbox_comes_with_an_update_and_goes_with_dropbox(self) -> None:
        postinst = (ROOT / "debian/postinst").read_text(encoding="utf-8")
        self.assertIn("triggered)", postinst)
        self.assertIn("interest-noawait /usr/share/applications/dropbox.desktop\n",
                      (ROOT / "debian/triggers").read_text(encoding="utf-8"))
        self.assertIn("/usr/lib/caramos-app-center/caramos-app-center-recipe "
                      "/usr/share/caramos-app-center/recipes/specs/dropbox.json refresh || true", postinst)
        self.assertIn("#DEBHELPER#", postinst)
        subprocess.run(["sh", "-n", str(ROOT / "debian/postinst")], check=True)

    def test_launchers(self) -> None:
        menu = (ROOT / "usr/share/applications/caramos-app-center.desktop").read_text(encoding="utf-8")
        autostart = (ROOT / "etc/xdg/autostart/caramos-app-center-first-run.desktop").read_text(encoding="utf-8")
        self.assertIn("Exec=/usr/bin/caramos-app-center\n", menu)
        self.assertIn("Exec=/usr/bin/caramos-app-center --first-run\n", autostart)
        self.assertIn("NoDisplay=true", autostart)
        # CaramOS Xfce (2 GB computers, school labs) shows the first-run picker too.
        self.assertIn("OnlyShowIn=X-Cinnamon;XFCE;\n", autostart)
        # The window's icon is the menu's (Xfce's window list reads the window's own icon).
        app = (ROOT / "usr/lib/python3/dist-packages/caramos_app_center/ui/app.py").read_text(encoding="utf-8")
        icon = re.search(r'^WINDOW_ICON = "([^"]+)"$', app, re.M)
        self.assertIsNotNone(icon)
        self.assertIn(f"Icon={icon.group(1)}\n", menu)
        self.assertIn("Gtk.Window.set_default_icon_name(WINDOW_ICON)", app)

    def test_translations_are_compiled_at_build_time(self) -> None:
        rules = (ROOT / "debian/rules").read_text(encoding="utf-8")
        makefile = (ROOT / "Makefile").read_text(encoding="utf-8")
        self.assertIn("$(MAKE) compile", rules)
        self.assertIn('msgfmt --check --output-file="usr/share/locale/$$lang/LC_MESSAGES/$(DOMAIN).mo"', makefile)
        self.assertIn("gettext", (ROOT / "debian/control").read_text(encoding="utf-8"))


class RecipeTests(unittest.TestCase):
    def recipes(self) -> list[Path]:
        return sorted(p for p in RECIPES.iterdir() if p.is_file())

    def test_recipes_are_executable_and_take_install_or_remove(self) -> None:
        for recipe in self.recipes():
            self.assertTrue(os.access(recipe, os.X_OK), recipe.name)
            source = recipe.read_text(encoding="utf-8")
            if source.startswith("#!/bin/bash"):
                self.assertIn(". /usr/share/caramos-app-center/recipes/lib/common.sh", source)
                self.assertIn('require_action "${1:-}"', source)
            else:
                self.assertIn('("install", "remove")', source)

    def test_make_compile_checks_every_python_recipe(self) -> None:
        makefile = (ROOT / "Makefile").read_text(encoding="utf-8")
        scripts = re.search(r"(?ms)^PY_SCRIPTS := (.*?)(?<!\\)\n", makefile).group(1).replace("\\\n", " ").split()
        for recipe in self.recipes():
            if recipe.read_text(encoding="utf-8").startswith("#!/usr/bin/python3"):
                self.assertIn(str(recipe.relative_to(ROOT)), scripts, recipe.name)

    def test_the_app_center_icon_is_a_png_at_every_size(self) -> None:
        """The CaramOS apps' icons (owner 18/12, made by assets/app-icons/make.py in the CaramOS repo): hicolor PNGs,
        and no SVG of the same name, which the icon theme would take first."""

        install = (ROOT / "debian/install").read_text(encoding="utf-8")
        for size in (16, 24, 32, 48, 64, 128, 256, 512):
            icon = f"usr/share/icons/hicolor/{size}x{size}/apps/caramos-app-center.png"
            self.assertIn(f"{icon} usr/share/icons/hicolor/{size}x{size}/apps/\n", install)
            data = (ROOT / icon).read_bytes()[:26]
            self.assertEqual(b"\x89PNG\r\n\x1a\n", data[:8], icon)
            self.assertEqual((size, size), (int.from_bytes(data[16:20], "big"), int.from_bytes(data[20:24], "big")), icon)
        self.assertEqual([], list((ROOT / "usr/share/icons").rglob("caramos-app-center.svg")))
        self.assertNotIn("caramos-app-center.svg", install)

    def test_zalo_launcher_uses_an_icon_the_package_ships(self) -> None:
        source = (RECIPES / "zalo-full").read_text(encoding="utf-8")
        self.assertIn("Icon=/usr/share/caramos-app-center/icons/zalo.svg", source)
        self.assertTrue((ROOT / "usr/share/caramos-app-center/icons/zalo.svg").is_file())

    def test_bash_recipes_parse(self) -> None:
        bash = shutil.which("bash")
        if bash is None:
            self.skipTest("bash not installed")
        for recipe in [*self.recipes(), RECIPES / "lib/common.sh"]:
            if recipe.read_text(encoding="utf-8").startswith(("#!/bin/bash", "# Shared")):
                subprocess.run([bash, "-n", str(recipe)], check=True)

    def test_shell_recipes_stay_on_https_and_name_their_package(self) -> None:
        for recipe in [*self.recipes(), RECIPES / "lib/common.sh"]:
            source = recipe.read_text(encoding="utf-8")
            if not source.startswith(("#!/bin/bash", "# Shared")):
                continue
            for line in source.splitlines():
                command = line.split("#", 1)[0]
                if re.search(r"\bcurl -", command):
                    self.assertIn('"${HTTPS_ONLY[@]}"', command, recipe.name)
                if re.match(r"\s*(install_deb|check_deb) ", command):
                    self.assertRegex(command, r'(install_deb|check_deb) "\S+" \S+', recipe.name)

    def test_the_package_goes_without_pythons_cache(self) -> None:
        rules = (ROOT / "debian/rules").read_text(encoding="utf-8")
        self.assertRegex(rules, r"(?m)^execute_after_dh_install:\n\tfind debian/caramos-app-center -name __pycache__ .*rm -rf")

    def test_a_release_is_tagged_on_main_only(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            def git(*args: str) -> None:
                subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@example.invalid", *args], cwd=folder, check=True,
                               capture_output=True)

            def check() -> int:
                return subprocess.run(["make", "-f", str(ROOT / "Makefile"), "check-main"], cwd=folder, check=False,
                                      capture_output=True).returncode

            git("init", "-q")
            git("commit", "-q", "--allow-empty", "-m", "main")
            git("update-ref", "refs/remotes/origin/main", "HEAD")
            self.assertEqual(0, check())
            git("commit", "-q", "--allow-empty", "-m", "branch")
            self.assertNotEqual(0, check())

    def test_downloads_use_https_only(self) -> None:
        for recipe in self.recipes():
            for url in re.findall(r"""https?://[^\s"')]+""", recipe.read_text(encoding="utf-8")):
                self.assertTrue(url.startswith("https://"), f"{recipe.name}: {url}")


if __name__ == "__main__":
    unittest.main()
