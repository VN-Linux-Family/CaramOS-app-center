"""WPS Office's scripts stopped at a Desktop folder name with spaces, such as the Vietnamese "Màn hình nền": WPS stayed
half-configured after installing, every later apt-get run failed on it, and it could not be removed (ticket H-1252).
The App Center repairs them before dpkg runs them."""

from __future__ import annotations

import io
import json
import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from caramos_app_center import helper, package_scripts
from caramos_app_center.catalog import parse_catalog

ROOT = Path(__file__).parents[1]
DATA = ROOT / "usr/share/caramos-app-center"
# The lines of wps-office 12.1.2.25882 that fail: prerm lines 303-308 (postinst 808-813 are the same).
WPS_LINES = r"""			export $(sed 's|$HOME|'"${FILENAME}"'|g' ${FILENAME}/.config/user-dirs.dirs | grep XDG_DESKTOP_DIR | grep -v '^#')
			XDG_DESKTOP_DIR=${XDG_DESKTOP_DIR#\"*}
			XDG_DESKTOP_DIR=${XDG_DESKTOP_DIR%*\"}
			export $(sed 's|$HOME|'"${FILENAME}"'|g' ${FILENAME}/.config/user-dirs.dirs | grep XDG_TEMPLATES_DIR | grep -v '^#')
			XDG_TEMPLATES_DIR=${XDG_TEMPLATES_DIR#\"*}
			XDG_TEMPLATES_DIR=${XDG_TEMPLATES_DIR%*\"}
"""
QUOTED_LINES = r"""			export "$(sed 's|$HOME|'"${FILENAME}"'|g' ${FILENAME}/.config/user-dirs.dirs | grep XDG_DESKTOP_DIR | grep -v '^#')"
			XDG_DESKTOP_DIR=${XDG_DESKTOP_DIR#\"*}
			XDG_DESKTOP_DIR=${XDG_DESKTOP_DIR%*\"}
			export "$(sed 's|$HOME|'"${FILENAME}"'|g' ${FILENAME}/.config/user-dirs.dirs | grep XDG_TEMPLATES_DIR | grep -v '^#')"
			XDG_TEMPLATES_DIR=${XDG_TEMPLATES_DIR#\"*}
			XDG_TEMPLATES_DIR=${XDG_TEMPLATES_DIR%*\"}
"""


def wps_script(lines: str) -> str:
    return f"""#!/bin/bash
set -e
# 中文注释 as in the WPS scripts
for FILENAME in "$HOMES"/*; do
		if true; then
{lines}		fi
	echo "desktop=${{XDG_DESKTOP_DIR}}"
	echo "templates=${{XDG_TEMPLATES_DIR}}"
done
"""


class RepairedTests(unittest.TestCase):
    def test_quotes_the_user_folder_lookups(self) -> None:
        self.assertEqual(QUOTED_LINES, package_scripts.repaired(WPS_LINES))

    def test_leaves_other_text_and_repaired_text_as_they_are(self) -> None:
        self.assertEqual(QUOTED_LINES, package_scripts.repaired(QUOTED_LINES))
        commented = "#" + WPS_LINES.splitlines()[0].lstrip() + "\n"
        for text in ("export PATH=/usr/bin\n", "export $(cat /etc/default/locale)\n", commented):
            self.assertEqual(text, package_scripts.repaired(text))


@unittest.skipUnless(shutil.which("bash"), "needs bash")
class ScriptRunTests(unittest.TestCase):
    """The lines as WPS runs them, for an account with Vietnamese folder names."""

    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)
        self.homes = self.folder / "home"
        config = self.homes / "caram/.config"
        config.mkdir(parents=True)
        (config / "user-dirs.dirs").write_text('# This file is written by xdg-user-dirs-update\n'
                                               'XDG_DESKTOP_DIR="$HOME/Màn hình nền"\n'
                                               'XDG_TEMPLATES_DIR="$HOME/Mẫu"\n', encoding="utf-8")

    def run_script(self, text: str) -> subprocess.CompletedProcess[str]:
        script = self.folder / "script"
        script.write_text(text, encoding="utf-8")
        return subprocess.run(["bash", str(script)], capture_output=True, text=True,
                              env={**os.environ, "HOMES": str(self.homes), "LC_ALL": "C.UTF-8"})

    def test_the_wps_lines_stop_the_script(self) -> None:
        result = self.run_script(wps_script(WPS_LINES))
        self.assertEqual(1, result.returncode)
        self.assertIn("`hình': not a valid identifier", result.stderr)

    def test_the_repaired_lines_read_the_whole_folder_name(self) -> None:
        result = self.run_script(package_scripts.repaired(wps_script(WPS_LINES)))
        self.assertEqual(0, result.returncode, result.stderr)
        home = self.homes / "caram"
        self.assertEqual(f"desktop={home}/Màn hình nền\ntemplates={home}/Mẫu\n", result.stdout)

    def test_folder_names_without_spaces_read_as_before(self) -> None:
        (self.homes / "caram/.config/user-dirs.dirs").write_text('XDG_DESKTOP_DIR="$HOME/Desktop"\n'
                                                                 'XDG_TEMPLATES_DIR="$HOME/Templates"\n')
        before = self.run_script(wps_script(WPS_LINES))
        after = self.run_script(package_scripts.repaired(wps_script(WPS_LINES)))
        self.assertEqual((0, 0), (before.returncode, after.returncode))
        self.assertEqual(before.stdout, after.stdout)


class RepairTests(unittest.TestCase):
    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.info = Path(folder.name)

    def write(self, name: str, text: str, mode: int = 0o755) -> Path:
        path = self.info / name
        path.write_text(text, encoding="utf-8")
        path.chmod(mode)
        return path

    def test_repairs_the_wps_scripts_dpkg_keeps(self) -> None:
        postinst = self.write("wps-office.postinst", wps_script(WPS_LINES))
        prerm = self.write("wps-office.prerm", wps_script(WPS_LINES), 0o700)
        postrm = self.write("wps-office.postrm", "#!/bin/bash\nexit 0\n")
        self.assertEqual([postinst, prerm], package_scripts.repair(self.info))
        self.assertEqual(package_scripts.repaired(wps_script(WPS_LINES)), postinst.read_text(encoding="utf-8"))
        self.assertEqual((0o755, 0o700), (postinst.stat().st_mode & 0o7777, prerm.stat().st_mode & 0o7777))
        self.assertEqual("#!/bin/bash\nexit 0\n", postrm.read_text(encoding="utf-8"))
        self.assertEqual([], package_scripts.repair(self.info))
        self.assertEqual(["wps-office.postinst", "wps-office.postrm", "wps-office.prerm"],
                         sorted(path.name for path in self.info.iterdir()))

    def test_leaves_other_packages_and_links_alone(self) -> None:
        other = self.write("other.postinst", wps_script(WPS_LINES))
        target = self.write("target", wps_script(WPS_LINES))
        (self.info / "wps-office.prerm").symlink_to(target)
        self.assertEqual([], package_scripts.repair(self.info))
        self.assertEqual(wps_script(WPS_LINES), other.read_text(encoding="utf-8"))
        self.assertEqual(wps_script(WPS_LINES), target.read_text(encoding="utf-8"))

    def test_the_dpkg_launcher_repairs_then_runs_dpkg(self) -> None:
        self.write("wps-office.postinst", wps_script(WPS_LINES))
        stderr = io.StringIO()
        with patch.object(package_scripts, "INFO_DIR", self.info), \
                patch.object(package_scripts.os, "execv") as execv, patch("sys.stderr", stderr):
            package_scripts.main(["--configure", "wps-office"])
        execv.assert_called_once_with("/usr/bin/dpkg", ["dpkg", "--configure", "wps-office"])
        self.assertIn("Màn hình nền", stderr.getvalue())
        self.assertEqual([], package_scripts.repair(self.info))

    def test_the_wps_recipe_runs_apt_get_through_the_launcher(self) -> None:
        recipe = (DATA / "recipes/wps-office").read_text(encoding="utf-8")
        self.assertIn("Dir::Bin::dpkg=/usr/lib/caramos-app-center/caramos-app-center-dpkg", recipe)
        self.assertIn('"${APT_GET[@]}" "${REPAIRING_DPKG[@]}" remove -y wps-office', recipe)
        self.assertIn('"${APT_GET[@]}" "${REPAIRING_DPKG[@]}" install -y --no-install-recommends "$WORK_DIR/wps-office.deb"', recipe)
        launcher = ROOT / "usr/lib/caramos-app-center/caramos-app-center-dpkg"
        self.assertTrue(os.access(launcher, os.X_OK))
        self.assertTrue(launcher.read_text(encoding="utf-8").startswith("#!/usr/bin/python3 -I\n"))


class HelperRepairTests(unittest.TestCase):
    """The helper repairs before an install or removal, once, which mends a WPS left half-configured."""

    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.recipes = Path(folder.name)
        recipe = self.recipes / "good"
        recipe.write_text("#!/bin/sh\necho PROGRESS 100\n", encoding="utf-8")
        recipe.chmod(0o755)
        data = json.loads((DATA / "catalog.json").read_text(encoding="utf-8"))
        base = next(app for app in data["apps"] if app["id"] == "zoom")
        base = {key: value for key, value in base.items() if key != "flathub"}
        apps = [dict(base, id="one", install={"recipe": "good"}, detect={"deb": "one"}),
                dict(base, id="two", install={"recipe": "good"}, detect={"deb": "two"})]
        self.catalog = parse_catalog({"schema": 1, "apps": apps, "categories": data["categories"], "steps": []},
                                     self.recipes)

    def run_helper(self, action: str, ids: list[str], repair) -> list[dict]:
        stream = io.StringIO()
        runner = helper.Helper(self.catalog, self.recipes, stream)
        runner.dpkg_interrupted = lambda: False
        runner.dependencies_broken = lambda: False  # never the test machine's own apt-get check (helper.APT_CHECK)
        runner.repair_scripts = repair
        self.assertEqual(helper.EXIT_OK, runner.run(action, ids))
        return [json.loads(line) for line in stream.getvalue().splitlines()]

    def test_repairs_once_before_the_first_app(self) -> None:
        calls = []

        def repair():
            calls.append(1)
            return [Path("/var/lib/dpkg/info/wps-office.postinst")]

        events = self.run_helper("install", ["one", "two"], repair)
        self.assertEqual([1], calls)
        logs = [event for event in events if event["event"] == "log"]
        self.assertEqual("one", logs[0]["id"])
        self.assertIn("Repaired /var/lib/dpkg/info/wps-office.postinst", logs[0]["line"])
        self.assertLess(events.index(logs[0]), next(i for i, e in enumerate(events) if e["event"] == "progress"))

    def test_also_before_a_removal(self) -> None:
        calls = []
        self.run_helper("remove", ["one"], lambda: calls.append(1) or [])
        self.assertEqual([1], calls)

    def test_a_repair_that_fails_does_not_stop_the_install(self) -> None:
        def repair():
            raise PermissionError("read-only")

        events = self.run_helper("install", ["one"], repair)
        self.assertIn("Could not repair package scripts: read-only", " ".join(e.get("line", "") for e in events))
        self.assertTrue(next(e for e in events if e["event"] == "done")["ok"])


if __name__ == "__main__":
    unittest.main()
