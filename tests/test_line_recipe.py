"""LINE through Wine (ticket H-1266): the catalog entry, the recipe that installs Wine and the menu entry, and the
launcher that sets LINE up for each user the first time it opens."""

from __future__ import annotations

import json
import os
import re
import shutil
import struct
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).parents[1]
DATA = ROOT / "usr/share/caramos-app-center"
RECIPE = DATA / "recipes/line"
LAUNCHER = ROOT / "usr/lib/caramos-app-center/line/caramos-line"
SHADOWS = ROOT / "usr/lib/caramos-app-center/line/hide-shadows.py"
COMMON = "/usr/share/caramos-app-center/recipes/lib/common.sh"


def entry() -> dict:
    data = json.loads((DATA / "catalog.json").read_text(encoding="utf-8"))
    return next(app for app in data["apps"] if app["id"] == "line")


class CatalogTests(unittest.TestCase):
    def test_entry_is_an_unofficial_recipe_that_warns_first(self) -> None:
        app = entry()
        self.assertEqual({"recipe": "line"}, app["install"])
        self.assertEqual({"deb": "caramos-line"}, app["detect"])
        self.assertEqual("wine", app["source"])
        self.assertEqual("chat", app["category"])
        for lang in ("vi", "en"):
            self.assertIn("Wine", app["warning"]["body"][lang])
            self.assertIn("LY Corporation", app["warning"]["body"][lang])
            self.assertEqual(4, len(app["warning"]["points"][lang]))
            self.assertIn("~/.local/share/caramos-line", app["remove_note"][lang])
        self.assertIn("không chính thức", app["warning"]["body"]["vi"])

    def test_icon_is_lines_own_128_px_png(self) -> None:
        icon = DATA / "icons" / entry()["icon"]
        header = icon.read_bytes()[:24]
        self.assertEqual(b"\x89PNG\r\n\x1a\n", header[:8])
        self.assertEqual((128, 128), struct.unpack(">II", header[16:24]))
        copyright_text = (ROOT / "debian/copyright").read_text(encoding="utf-8")
        self.assertIn("line.png is the icon of LINE's own", copyright_text)

    def test_line_desktop_licence_is_kept(self) -> None:
        copyright_text = (ROOT / "debian/copyright").read_text(encoding="utf-8")
        self.assertIn("Files: usr/lib/caramos-app-center/line/*\nCopyright: 2026 michaelyshung", copyright_text)
        self.assertIn("\nLicense: MIT\n Permission is hereby granted, free of charge", copyright_text)
        self.assertIn("Based on line-desktop 0.1.0 by michaelyshung", LAUNCHER.read_text(encoding="utf-8"))

    def test_files_the_launcher_and_menu_entry_use_are_shipped(self) -> None:
        self.assertTrue(os.access(LAUNCHER, os.X_OK))
        source = LAUNCHER.read_text(encoding="utf-8")
        self.assertIn('SHADOW_HELPER="/usr/lib/caramos-app-center/line/hide-shadows.py"', source)
        self.assertIn('ICON="/usr/share/caramos-app-center/icons/line.png"', source)
        self.assertTrue(SHADOWS.is_file())
        makefile = (ROOT / "Makefile").read_text(encoding="utf-8")
        self.assertIn("usr/lib/caramos-app-center/line/hide-shadows.py", makefile)
        recipe = RECIPE.read_text(encoding="utf-8")
        self.assertIn("Exec=/usr/lib/caramos-app-center/line/caramos-line open\n", recipe)
        self.assertIn("Icon=/usr/share/caramos-app-center/icons/line.png\n", recipe)


FAKE_TOOL = """#!/bin/bash
echo "$(basename "$0") $*" >> "$CALLS"
case "$(basename "$0") $1" in
    "dpkg --print-foreign-architectures") cat "$FOREIGN" 2>/dev/null ;;
    "dpkg-query -W") for want in "${@: -1}"; do grep -qx "$want" "$INSTALLED" 2>/dev/null && printf 'ii '; done ;;
    "dpkg-deb --root-owner-group") cp "$4/DEBIAN/control" "$5" ;;
esac
exit 0
"""


@unittest.skipUnless(shutil.which("bash"), "bash is needed")
class RecipeTests(unittest.TestCase):
    """The recipe with apt-get, dpkg, dpkg-query, dpkg-deb and apt-mark replaced by tools that write down their
    arguments."""

    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        tools = self.root / "bin"
        tools.mkdir()
        for name in ("apt-get", "dpkg", "dpkg-query", "dpkg-deb", "apt-mark"):
            (tools / name).write_text(FAKE_TOOL, encoding="utf-8")
            (tools / name).chmod(0o755)
        self.tools = tools
        self.state = self.root / "state"
        self.installed = self.root / "installed"
        self.foreign = self.root / "foreign"
        self.calls = self.root / "calls"

    def run_recipe(self, action: str) -> list[str]:
        source = RECIPE.read_text(encoding="utf-8").replace(COMMON, str(DATA / "recipes/lib/common.sh"))
        source = source.replace("STATE_DIR=/var/lib/caramos-app-center", f"STATE_DIR='{self.state}'")
        script = self.root / "line"
        script.write_text(source, encoding="utf-8")
        # common.sh sets PATH; the fake tools go in front of it afterwards.
        run = f". '{script}'\nexport PATH='{self.tools}':\"$PATH\"\nmain {action}\n"
        result = subprocess.run(["bash", "-c", run, "test"], capture_output=True, text=True, timeout=60,
                                env={**os.environ, "CALLS": str(self.calls), "INSTALLED": str(self.installed),
                                     "FOREIGN": str(self.foreign)})
        self.assertEqual(0, result.returncode, result.stdout + result.stderr)
        self.output = result.stdout
        return self.calls.read_text(encoding="utf-8").splitlines() if self.calls.exists() else []

    def apt(self, calls: list[str]) -> list[str]:
        return [call for call in calls if call.startswith(("apt-get", "apt-mark", "dpkg --add"))]

    def test_install_adds_i386_builds_the_package_and_installs_it_with_wine32(self) -> None:
        calls = self.apt(self.run_recipe("install"))
        self.assertEqual("dpkg --add-architecture i386", calls[0])
        self.assertTrue(calls[1].endswith(" update"))
        install = calls[2].split()
        self.assertEqual(["install", "-y"], install[-4:-2])
        self.assertTrue(install[-2].endswith("/caramos-line_1.0_all.deb"))
        self.assertEqual("wine32:i386", install[-1])
        self.assertTrue((self.state / "line-added-wine32").exists())
        self.assertIn("PROGRESS 100", self.output)

    def test_install_keeps_i386_and_wine32_that_were_there(self) -> None:
        self.foreign.write_text("i386\n", encoding="utf-8")
        self.installed.write_text("wine32:i386\n", encoding="utf-8")
        calls = self.apt(self.run_recipe("install"))
        self.assertFalse(any(call.startswith("dpkg --add") for call in calls))
        self.assertFalse((self.state / "line-added-wine32").exists())

    def test_remove_marks_wine32_auto_only_when_the_recipe_installed_it(self) -> None:
        self.installed.write_text("caramos-line\nwine32:i386\n", encoding="utf-8")
        self.state.mkdir()
        (self.state / "line-added-wine32").write_text("", encoding="utf-8")
        calls = self.apt(self.run_recipe("remove"))
        self.assertTrue(calls[0].startswith("apt-get") and calls[0].endswith("remove -y caramos-line"))
        self.assertEqual("apt-mark auto wine32:i386", calls[1])
        self.assertFalse((self.state / "line-added-wine32").exists())

    def test_remove_leaves_a_wine32_of_the_users_alone(self) -> None:
        self.installed.write_text("caramos-line\nwine32:i386\n", encoding="utf-8")
        calls = self.apt(self.run_recipe("remove"))
        self.assertEqual(1, len(calls))
        self.assertTrue(calls[0].endswith("remove -y caramos-line"))

    def test_remove_with_nothing_installed_does_nothing(self) -> None:
        self.assertEqual([], self.apt(self.run_recipe("remove")))


@unittest.skipUnless(shutil.which("dpkg-deb"), "dpkg-deb is needed")
class PackageTests(unittest.TestCase):
    """build_package with the real dpkg-deb."""

    def test_builds_caramos_line_with_its_dependencies_and_menu_entry(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            source = RECIPE.read_text(encoding="utf-8").replace(COMMON, str(DATA / "recipes/lib/common.sh"))
            script = Path(folder) / "line"
            script.write_text(source, encoding="utf-8")
            result = subprocess.run(["bash", "-c", f". '{script}'\nbuild_package '{folder}'"], capture_output=True,
                                    text=True, timeout=60)
            self.assertEqual(0, result.returncode, result.stderr)
            deb = result.stdout.strip()
            self.assertEqual(f"{folder}/caramos-line_1.0_all.deb", deb)
            fields = subprocess.run(["dpkg-deb", "-f", deb, "Package", "Architecture", "Depends"], check=True,
                                    capture_output=True, text=True).stdout
            self.assertIn("Package: caramos-line\nArchitecture: all\n", fields)
            for dependency in ("wine (>= 9.0~)", "wine64", "osslsigncode", "fonts-symbola", "python3"):
                self.assertIn(dependency, fields)
            # Ubuntu 24.04's Wine; "wine (>= 9.0)" refused it ("held broken packages" on CaramOS 1.5.4).
            bound = re.search(r"wine \(>= ([^)]+)\)", fields).group(1)
            subprocess.run(["dpkg", "--compare-versions", "9.0~repack-4build3", "ge", bound], check=True)
            listing = subprocess.run(["dpkg-deb", "-c", deb], check=True, capture_output=True, text=True).stdout
            self.assertIn("root/root", listing)
            self.assertIn("./usr/share/applications/caramos-line.desktop", listing)
            desktop = subprocess.run(["dpkg-deb", "--fsys-tarfile", deb], check=True, capture_output=True).stdout
            self.assertIn(b"Name=LINE\n", desktop)
            self.assertIn(b"Comment[vi]=LINE b\xe1\xba\xa3n Windows ch\xe1\xba\xa1y qua Wine", desktop)


@unittest.skipUnless(shutil.which("bash"), "bash is needed")
class LauncherTests(unittest.TestCase):
    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.home = Path(folder.name)
        self.tools = self.home / "bin"
        self.tools.mkdir()
        for name, body in (("wine", "exit 0"), ("notify-send", 'echo "notify $*" >> "$HOME/log"'),
                           ("xdg-user-dir", 'echo "$HOME/Màn hình nền"')):
            (self.tools / name).write_text(f"#!/bin/sh\n{body}\n", encoding="utf-8")
            (self.tools / name).chmod(0o755)
        self.desktop = self.home / "Màn hình nền"
        self.desktop.mkdir()

    def bash(self, script: str, *args: str, zero: str = "bash") -> subprocess.CompletedProcess:
        env = {"HOME": str(self.home), "PATH": f"{self.tools}:/usr/bin:/bin", "LANG": "vi_VN.UTF-8"}
        return subprocess.run(["bash", "-c", f". '{LAUNCHER}'\n{script}", zero, *args], capture_output=True,
                              text=True, timeout=60, env=env)

    def test_help_lists_open_and_no_uninstall(self) -> None:
        result = subprocess.run([str(LAUNCHER), "--help"], capture_output=True, text=True, timeout=30,
                                env={"HOME": str(self.home), "PATH": "/usr/bin:/bin"})
        self.assertEqual(0, result.returncode, result.stderr)
        self.assertIn("  open ", result.stdout)
        self.assertNotIn("uninstall", result.stdout)
        self.assertFalse((self.home / ".local").exists())

    def test_sourcing_runs_nothing(self) -> None:
        result = self.bash("echo sourced")
        self.assertEqual(0, result.returncode, result.stderr)
        self.assertEqual("sourced\n", result.stdout)

    def test_prefix_and_log_are_in_its_own_folder(self) -> None:
        result = self.bash('echo "$WINEPREFIX $LOG"')
        data = self.home / ".local/share/caramos-line"
        self.assertEqual(f"{data}/prefix {data}/line.log\n", result.stdout)

    def test_removes_lines_windows_shortcut_but_not_a_users_file(self) -> None:
        shortcut = self.desktop / "LINE.lnk"
        shortcut.write_bytes(b"L\x00\x00\x00\x01\x14\x02\x00" + b"\x00" * 64)
        result = self.bash("remove_windows_shortcut")
        self.assertEqual(0, result.returncode, result.stderr)
        self.assertFalse(shortcut.exists())
        shortcut.write_text("notes about LINE\n", encoding="utf-8")
        self.bash("remove_windows_shortcut")
        self.assertTrue(shortcut.exists())

    def test_open_sets_line_up_the_first_time_only(self) -> None:
        setup = self.home / "fake-caramos-line"
        exe = self.home / ".local/share/caramos-line/prefix/drive_c/users/caram/AppData/Local/LINE/bin/LineLauncher.exe"
        setup.write_text(f'#!/bin/sh\necho "setup $1" >> "$HOME/log"\nmkdir -p "{exe.parent}"\ntouch "{exe}"\n',
                         encoding="utf-8")
        setup.chmod(0o755)
        script = 'cmd_run() { echo "run" >> "$HOME/log"; }\ncmd_open'
        for _ in range(2):
            result = self.bash(script, zero=str(setup))
            self.assertEqual(0, result.returncode, result.stderr)
        log = (self.home / "log").read_text(encoding="utf-8").splitlines()
        self.assertTrue(log[0].startswith("notify -a LINE -i /usr/share/caramos-app-center/icons/line.png LINE Đang"))
        self.assertEqual(["setup setup", "run", "run"], log[1:])

    def test_open_says_when_setup_fails(self) -> None:
        setup = self.home / "fake-caramos-line"
        setup.write_text("#!/bin/sh\nexit 3\n", encoding="utf-8")
        setup.chmod(0o755)
        result = self.bash('cmd_run() { echo "run" >> "$HOME/log"; }\ncmd_open', zero=str(setup))
        self.assertEqual(1, result.returncode)
        self.assertIn("LINE could not be set up", result.stderr)
        self.assertNotIn("run", (self.home / "log").read_text(encoding="utf-8").splitlines())


if __name__ == "__main__":
    unittest.main()
