"""Installs that used to fail for reasons outside the app (tickets H-1091, H-1094, H-1096):

- a package dpkg could not finish (an NVIDIA driver whose module does not build) fails every apt-get install,
  though the app itself gets installed: the app counts as installed, otherwise the broken package is named;
- the CaramOS installer on the live USB keeps debconf locked: an install that fails for it waits until it is
  free and tries once more, or says so; other installs do not wait;
- a source that no longer works fails apt-get update: the install goes on with the lists there are;
- a download cut in the middle goes on from where it stopped;
- an install that stopped between unpacking and configuring left packages without what they depend on (the live USB
  dropped off in the middle, H-1263): apt-get -f install finishes it first, unless it would remove a package.
"""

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

from caramos_app_center import helper, problem
from caramos_app_center.catalog import parse_catalog
from caramos_app_center.pkgdb import Package
from caramos_app_center.protected import load_protected

ROOT = Path(__file__).parents[1]
DATA = ROOT / "usr/share/caramos-app-center"
DPKG_FAILURE = """Setting up vlc (3.0.20-3build6) ...
Errors were encountered while processing:
 nvidia-dkms-470
 nvidia-driver-470
E: Sub-process /usr/bin/dpkg returned an error code (1)
"""


class HelperTests(unittest.TestCase):
    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.recipes = Path(folder.name)
        self.output = self.recipes / "output.txt"
        self.output.write_text(DPKG_FAILURE, encoding="utf-8")
        self.write_recipe("broken-dpkg", f"cat '{self.output}'\nexit 100\n")
        self.write_recipe("good", "echo PROGRESS 100\n")
        # Fails the first time as ttf-mscorefonts-installer did next to the running installer (H-1091).
        marker = self.recipes / "tried"
        self.write_recipe("fonts", f"""if [ ! -e '{marker}' ]; then
    touch '{marker}'
    echo 'debconf: DbDriver "config": /var/cache/debconf/config.dat is locked by another process: Resource temporarily unavailable'
    exit 1
fi
echo PROGRESS 100
""")
        data = json.loads((DATA / "catalog.json").read_text(encoding="utf-8"))
        base = next(app for app in data["apps"] if app["id"] == "zoom")
        base = {key: value for key, value in base.items() if key != "flathub"}   # each Flathub id once
        apt_base = {key: value for key, value in base.items() if key != "source"}   # only a recipe has a source
        apps = [dict(base, id="chrome-test", install={"recipe": "broken-dpkg"}, detect={"deb": "chrome-test"}),
                dict(base, id="good-app", install={"recipe": "good"}, detect={"deb": "good-app"}),
                dict(base, id="fonts-test", install={"recipe": "fonts"}, detect={"deb": "fonts-test"}),
                dict(apt_base, id="vlc-test", install={"apt": ["vlc"]}, detect={"deb": "vlc"}),
                dict(apt_base, id="pinyin-test", install={"apt": ["fcitx5-chinese-addons", "fcitx5-pinyin"]},
                     detect={"deb": "fcitx5-pinyin"}, recommends=False)]
        self.catalog = parse_catalog({"schema": 1, "apps": apps, "categories": data["categories"], "steps": []},
                                     self.recipes)

    def write_recipe(self, name: str, body: str) -> None:
        path = self.recipes / name
        path.write_text("#!/bin/sh\n" + body, encoding="utf-8")
        path.chmod(0o755)

    def run_helper(self, ids: list[str], *, installed: set[str] = frozenset(), locked=lambda: False,
                   wait: float = 0, interrupted=lambda: False, broken=lambda: False,
                   removals=lambda: []) -> tuple[int, list[dict]]:
        stream = io.StringIO()
        runner = helper.Helper(self.catalog, self.recipes, stream)
        runner.installed_apps = lambda catalog: set(installed)
        runner.dpkg_interrupted = interrupted
        runner.dependencies_broken = broken
        runner.fix_removals = removals
        runner.debconf_locked = locked
        runner.debconf_wait = wait
        with patch.object(helper, "DEBCONF_POLL", 0.01):
            code = runner.run("install", ids)
        return code, [json.loads(line) for line in stream.getvalue().splitlines()]

    def done(self, events: list[dict], app_id: str) -> dict:
        return next(event for event in events if event["event"] == "done" and event["id"] == app_id)

    def test_an_app_installed_despite_another_broken_package_counts_as_installed(self) -> None:
        code, events = self.run_helper(["chrome-test"], installed={"chrome-test"})
        self.assertEqual(helper.EXIT_OK, code)
        self.assertEqual({"event": "done", "id": "chrome-test", "ok": True}, self.done(events, "chrome-test"))
        self.assertIn("dpkg could not finish other packages: nvidia-dkms-470, nvidia-driver-470",
                      " ".join(event.get("line", "") for event in events))

    def test_otherwise_the_broken_packages_are_named(self) -> None:
        code, events = self.run_helper(["chrome-test"])
        self.assertEqual(helper.EXIT_FAILED, code)
        done = self.done(events, "chrome-test")
        self.assertEqual(("broken-packages", ["nvidia-dkms-470", "nvidia-driver-470"]), (done["code"], done["packages"]))
        self.assertIn("Driver Check", problem.failure_text(done))
        self.assertIn("nvidia-dkms-470, nvidia-driver-470", problem.failure_text(done))

    def log_text(self, events: list[dict]) -> str:
        return " ".join(event.get("line", "") for event in events)

    def test_an_install_debconf_was_locked_for_waits_and_tries_again(self) -> None:
        states = iter([True, True, False])
        code, events = self.run_helper(["fonts-test"], locked=lambda: next(states, False), wait=60)
        self.assertEqual(helper.EXIT_OK, code)
        self.assertTrue(self.done(events, "fonts-test")["ok"])
        self.assertIn("Waiting for another program", self.log_text(events))
        self.assertIn("trying once more", self.log_text(events))

    def test_an_installer_that_keeps_debconf_locked_is_reported(self) -> None:
        code, events = self.run_helper(["fonts-test"], locked=lambda: True, wait=0)
        self.assertEqual(helper.EXIT_FAILED, code)
        done = self.done(events, "fonts-test")
        self.assertEqual("busy", done["code"])
        self.assertIn("the CaramOS installer", problem.failure_text(done))

    def test_other_installs_do_not_wait_for_debconf(self) -> None:
        code, events = self.run_helper(["good-app"], locked=lambda: True, wait=0)
        self.assertEqual(helper.EXIT_OK, code)
        self.assertNotIn("Waiting for another program", self.log_text(events))
        code, events = self.run_helper(["chrome-test"], locked=lambda: True, wait=0)
        self.assertEqual("broken-packages", self.done(events, "chrome-test")["code"])

    def test_a_failed_apt_get_update_does_not_stop_the_install(self) -> None:
        calls = []

        def fake_stream(args, on_line, *, env=None, timeout=helper.RECIPE_TIMEOUT):
            calls.append(args)
            if "update" in args:
                on_line("E: The repository 'cdrom://Linux Mint 22.3 _Zena_ - Release amd64 20260108 noble Release' "
                        "does not have a Release file.")
                return 100
            return 0

        with patch.object(helper, "_stream", side_effect=fake_stream):
            code, events = self.run_helper(["vlc-test"])
        self.assertEqual(helper.EXIT_OK, code)
        self.assertEqual(2, len(calls))
        self.assertTrue(self.done(events, "vlc-test")["ok"])


    def test_dpkg_asks_nothing_about_configuration_files(self) -> None:
        """The helper has no terminal: at a configuration file question dpkg read end-of-file and failed (H-1207)."""

        calls = []

        def fake_stream(args, on_line, *, env=None, timeout=helper.RECIPE_TIMEOUT):
            calls.append((args, env))
            return 0

        with patch.object(helper, "_stream", side_effect=fake_stream):
            code, _events = self.run_helper(["vlc-test"])
        self.assertEqual(helper.EXIT_OK, code)
        args, env = next(call for call in calls if "install" in call[0])
        options = args[:args.index("install")]
        for option in ("Dpkg::Options::=--force-confdef", "Dpkg::Options::=--force-confold"):
            self.assertEqual("-o", options[options.index(option) - 1])
        self.assertEqual("noninteractive", env["DEBIAN_FRONTEND"])
        common = (DATA / "recipes/lib/common.sh").read_text(encoding="utf-8")
        self.assertIn("-o Dpkg::Options::=--force-confdef -o Dpkg::Options::=--force-confold", common)

    def test_recommends_false_installs_only_what_the_packages_need(self) -> None:
        """Pinyin without the Qt WebEngine dictionary manager it recommends (ticket H-1232); other apps as before,
        and a removal takes no option."""

        calls = []

        def fake_stream(args, on_line, *, env=None, timeout=helper.RECIPE_TIMEOUT):
            calls.append(args)
            return 0

        with patch.object(helper, "_stream", side_effect=fake_stream):
            code, _events = self.run_helper(["pinyin-test", "vlc-test"])
        self.assertEqual(helper.EXIT_OK, code)
        installs = [args for args in calls if "install" in args]
        pinyin = next(args for args in installs if "fcitx5-pinyin" in args)
        self.assertEqual(["install", "--no-install-recommends", "--", "fcitx5-chinese-addons", "fcitx5-pinyin"],
                         pinyin[pinyin.index("install"):])
        vlc = next(args for args in installs if "vlc" in args)
        self.assertEqual(["install", "--", "vlc"], vlc[vlc.index("install"):])

        calls.clear()
        runner = helper.Helper(self.catalog, self.recipes, io.StringIO())
        runner.dependencies_broken = lambda: False  # never the test machine's own apt-get check (helper.APT_CHECK)
        runner.installed_apps = lambda catalog: {"pinyin-test"}
        runner.removed_along = lambda packages: []
        with patch.object(helper, "_stream", side_effect=fake_stream):
            runner.run("remove", ["pinyin-test"])
        removal = next(args for args in calls if "remove" in args)
        self.assertEqual(["remove", "--", "fcitx5-chinese-addons", "fcitx5-pinyin"], removal[removal.index("remove"):])

    def test_an_interrupted_dpkg_is_finished_first_once(self) -> None:
        """dpkg stopped half-way (the computer was turned off while it installed): every apt-get install failed with
        "dpkg was interrupted" until someone ran dpkg --configure -a (CaramOS tickets H-1218, H-1221)."""

        calls = []

        def fake_stream(args, on_line, *, env=None, timeout=helper.RECIPE_TIMEOUT):
            calls.append(args)
            return 0

        with patch.object(helper, "_stream", side_effect=fake_stream):
            code, events = self.run_helper(["vlc-test", "good-app"], interrupted=lambda: True)
        self.assertEqual(helper.EXIT_OK, code)
        self.assertEqual(helper.DPKG_CONFIGURE, calls[0])
        self.assertEqual(1, calls.count(helper.DPKG_CONFIGURE))
        self.assertIn("--force-confold", helper.DPKG_CONFIGURE)
        lines = [event["line"] for event in events if event.get("event") == "log"]
        self.assertTrue(any("interrupted" in line for line in lines))

    def test_a_sound_dpkg_is_left_alone(self) -> None:
        calls = []

        def fake_stream(args, on_line, *, env=None, timeout=helper.RECIPE_TIMEOUT):
            calls.append(args)
            return 0

        with patch.object(helper, "_stream", side_effect=fake_stream):
            self.run_helper(["vlc-test"])
        self.assertNotIn(helper.DPKG_CONFIGURE, calls)

    def fake_runs(self) -> tuple[list[list[str]], object]:
        calls = []

        def fake_stream(args, on_line, *, env=None, timeout=helper.RECIPE_TIMEOUT):
            calls.append(args)
            return 0

        return calls, fake_stream

    def test_packages_left_without_their_dependencies_are_fixed_first_once(self) -> None:
        """The live USB dropped off while the Microsoft fonts installed: ubuntu-release-upgrader-core never came, and
        every install after it failed, "Unmet dependencies. Try 'apt --fix-broken install'" (CaramOS ticket H-1263)."""

        calls, fake_stream = self.fake_runs()
        checks = []
        with patch.object(helper, "_stream", side_effect=fake_stream):
            code, events = self.run_helper(["vlc-test", "good-app"], broken=lambda: checks.append(1) or True)
        self.assertEqual(helper.EXIT_OK, code)
        self.assertEqual(1, len(checks))
        self.assertEqual(helper.APT_FIX, calls[0])
        self.assertEqual(1, calls.count(helper.APT_FIX))
        self.assertEqual(["-f", "install"], helper.APT_FIX[-2:])
        self.assertIn("--force-confold", " ".join(helper.APT_FIX))
        self.assertIn("--no-remove", helper.APT_FIX)
        self.assertIn("apt-get -f install", self.log_text(events))

    def test_the_fix_runs_after_an_interrupted_dpkg_is_finished(self) -> None:
        calls, fake_stream = self.fake_runs()
        with patch.object(helper, "_stream", side_effect=fake_stream):
            self.run_helper(["vlc-test"], interrupted=lambda: True, broken=lambda: True)
        self.assertEqual([helper.DPKG_CONFIGURE, helper.APT_FIX], calls[:2])

    def test_a_fix_that_would_remove_packages_is_left_alone(self) -> None:
        calls, fake_stream = self.fake_runs()
        with patch.object(helper, "_stream", side_effect=fake_stream):
            self.run_helper(["vlc-test"], broken=lambda: True,
                            removals=lambda: ["ttf-mscorefonts-installer", "update-manager-core"])
        self.assertNotIn(helper.APT_FIX, calls)

    def test_a_fix_apt_get_cannot_simulate_is_left_alone(self) -> None:
        calls, fake_stream = self.fake_runs()
        with patch.object(helper, "_stream", side_effect=fake_stream):
            code, events = self.run_helper(["vlc-test"], broken=lambda: True, removals=lambda: None)
        self.assertNotIn(helper.APT_FIX, calls)
        self.assertIn("could not", self.log_text(events))

    def test_sound_dependencies_are_left_alone(self) -> None:
        calls, fake_stream = self.fake_runs()
        simulated = []
        with patch.object(helper, "_stream", side_effect=fake_stream):
            self.run_helper(["vlc-test"], removals=lambda: simulated.append(1) or [])
        self.assertNotIn(helper.APT_FIX, calls)
        self.assertEqual([], simulated)

    def test_only_unmet_dependencies_count_as_broken(self) -> None:
        unmet = ("The following packages have unmet dependencies:\n"
                 " update-manager-core : Depends: ubuntu-release-upgrader-core (>= 1:18.04.9) but it is not installed\n"
                 "E: Unmet dependencies. Try 'apt --fix-broken install' with no packages (or specify a solution).\n")
        self.assertTrue(helper.dependencies_broken(lambda args: (100, unmet)))
        self.assertFalse(helper.dependencies_broken(lambda args: (0, "")))
        self.assertFalse(helper.dependencies_broken(lambda args: (100, "E: Could not open lock file /var/lib/dpkg/lock")))
        self.assertFalse(helper.dependencies_broken(lambda args: (-1, "")))
        asked = []
        helper.dependencies_broken(lambda args: asked.append(args) or (0, ""))
        self.assertEqual(helper.APT_CHECK, asked[0])

    def test_the_fix_simulation_names_what_it_would_remove(self) -> None:
        fixes = ("0 upgraded, 1 newly installed, 0 to remove and 33 not upgraded.\n"
                 "Inst ubuntu-release-upgrader-core (1:24.04.29 Ubuntu:24.04/noble-updates [all])\n"
                 "Conf ubuntu-release-upgrader-core (1:24.04.29 Ubuntu:24.04/noble-updates [all])\n")
        removes = ("0 upgraded, 0 newly installed, 3 to remove and 33 not upgraded.\n"
                   "Remv ttf-mscorefonts-installer [3.8.1ubuntu1] [update-manager-core:amd64 ]\n"
                   "Remv update-notifier-common [3.192.68.2] [update-manager-core:amd64 ]\n"
                   "Remv update-manager-core:amd64 [1:24.04.12]\n")
        self.assertEqual([], helper.fix_removals(lambda args: (0, fixes)))
        self.assertEqual(["ttf-mscorefonts-installer", "update-manager-core", "update-notifier-common"],
                         helper.fix_removals(lambda args: (0, removes)))
        self.assertIsNone(helper.fix_removals(lambda args: (100, "E: Unable to correct problems")))
        asked = []
        helper.fix_removals(lambda args: asked.append(args) or (0, ""))
        self.assertEqual(helper.APT_FIX_SIM, asked[0])
        self.assertIn("-s", helper.APT_FIX_SIM)

    def test_journal_files_named_by_number_mean_interrupted(self) -> None:
        updates = self.recipes / "updates"
        updates.mkdir()
        self.assertFalse(helper.dpkg_interrupted(updates))
        (updates / "tmp.i").write_text("", encoding="utf-8")
        self.assertFalse(helper.dpkg_interrupted(updates))
        (updates / "0001").write_text("", encoding="utf-8")
        self.assertTrue(helper.dpkg_interrupted(updates))
        self.assertFalse(helper.dpkg_interrupted(updates / "missing"))


class DpkgErrorsTests(unittest.TestCase):
    def test_reads_the_packages_dpkg_could_not_configure(self) -> None:
        errors = helper.DpkgErrors()
        for line in DPKG_FAILURE.splitlines():
            errors.feed(line)
        self.assertEqual(["nvidia-dkms-470", "nvidia-driver-470"], errors.packages)

    def test_the_lock_check_follows_flock(self) -> None:
        with tempfile.NamedTemporaryFile() as handle:
            path = Path(handle.name)
            self.assertFalse(helper.debconf_locked(path))
            import fcntl
            with path.open("rb") as other:
                fcntl.flock(other, fcntl.LOCK_EX)
                self.assertTrue(helper.debconf_locked(path))
            self.assertFalse(helper.debconf_locked(path))
        self.assertFalse(helper.debconf_locked(Path("/nonexistent/config.dat")))


class FailureTextTests(unittest.TestCase):
    def test_codes_and_plain_errors(self) -> None:
        self.assertEqual("curl: (56) Recv failure", problem.failure_text({"error": "curl: (56) Recv failure"}))
        text = problem.failure_text({"code": "broken-packages", "packages": ["libfoo"], "error": "x"})
        self.assertIn("libfoo", text)
        self.assertNotIn("Driver Check", text)


@unittest.skipUnless(shutil.which("bash"), "bash is needed")
class DownloadTests(unittest.TestCase):
    """common.sh download() with a fake curl that is cut off twice."""

    def test_a_cut_download_goes_on(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            tools = root / "bin"
            tools.mkdir()
            (tools / "curl").write_text("""#!/bin/sh
echo "$*" >> "$ARGS"
case " $* " in *" -fsIL "*) printf 'HTTP/1.1 200 OK\\r\\ncontent-length: 4\\r\\n\\r\\n'; exit 0 ;; esac
count=$(cat "$COUNT" 2>/dev/null || echo 0); count=$((count + 1)); echo "$count" > "$COUNT"
while [ "$#" -gt 0 ]; do [ "$1" = -o ] && out="$2"; shift; done
if [ "$count" -le 2 ]; then printf 'da' >> "$out"; echo "curl: (56) Recv failure: Connection reset by peer" >&2; exit 56; fi
printf 'ta' >> "$out"
""", encoding="utf-8")
            (tools / "curl").chmod(0o755)
            (tools / "sleep").write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
            (tools / "sleep").chmod(0o755)
            script = (f". '{DATA}/recipes/lib/common.sh'\nexport PATH='{tools}':\"$PATH\"\n"
                      f"download https://example.invalid/file '{root}/file'\n")
            result = subprocess.run(["bash", "-c", script], capture_output=True, text=True, timeout=60,
                                    env={**os.environ, "COUNT": str(root / "count"), "ARGS": str(root / "args")})
            self.assertEqual(0, result.returncode, result.stdout + result.stderr)
            calls = (root / "args").read_text(encoding="utf-8").splitlines()
            self.assertEqual(4, len(calls))   # the size, then three times the file: each https only, redirects too
            self.assertEqual([], [call for call in calls if "--proto =https --proto-redir =https" not in call])
            # A download that stands still ends by itself, and so does asking for its size.
            self.assertIn("--max-time 60", calls[0])
            self.assertEqual([], [call for call in calls[1:] if "--speed-limit 1024 --speed-time 120" not in call])
            self.assertEqual("3", (root / "count").read_text(encoding="utf-8").strip())
            self.assertIn("trying again (2/5)", result.stdout)
            self.assertEqual("dadata", (root / "file").read_text(encoding="utf-8"))

    # Owner check 13/12: an install on a computer whose apt lists were a week old stopped at a 404.
    APT = """#!/bin/sh
echo "$*" >> "$LOG"
case " $* " in *" update "*) touch "$FRESH"; exit 0 ;; esac
[ -e "$FRESH" ] && [ -z "$BROKEN" ] && exit 0
if [ -n "$BROKEN" ]; then echo "E: Sub-process /usr/bin/dpkg returned an error code (1)" >&2
else echo "E: Failed to fetch http://archive.ubuntu.com/ubuntu/pool/main/x/x.deb  404  Not Found" >&2; fi
exit 100
"""

    def run_install_deb(self, broken: bool, package: str = "x") -> tuple[subprocess.CompletedProcess, list[str]]:
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            (root / "apt-get").write_text(self.APT, encoding="utf-8")
            (root / "apt-get").chmod(0o755)
            (root / "log").touch()
            script = (f". '{DATA}/recipes/lib/common.sh'\nAPT_GET=('{root}/apt-get' -o DPkg::Lock::Timeout=600)\n"
                      f"dpkg-deb() {{ echo '{package}'; [ -n '{package}' ]; }}\n"
                      "install_deb /tmp/x.deb x\necho finished\n")
            result = subprocess.run(["bash", "-c", script], capture_output=True, text=True, timeout=60,
                                    env={**os.environ, "LOG": str(root / "log"), "FRESH": str(root / "fresh"),
                                         "BROKEN": "1" if broken else ""})
            return result, (root / "log").read_text(encoding="utf-8").splitlines()

    def test_old_package_lists_are_read_again_once(self) -> None:
        result, calls = self.run_install_deb(broken=False)
        self.assertEqual(0, result.returncode, result.stdout + result.stderr)
        self.assertEqual(["install", "update", "install"], [call.split()[2] for call in calls])
        self.assertIn("reading them again (apt-get update)", result.stdout)
        self.assertIn("finished", result.stdout)

    def test_only_the_recipe_s_own_package_is_installed(self) -> None:
        for package, named in (("other", "(other)"), ("", "(not a package)")):
            result, calls = self.run_install_deb(broken=False, package=package)
            self.assertNotEqual(0, result.returncode)
            self.assertEqual([], calls)
            self.assertIn(f"The download is not the package x {named}", result.stderr)

    def test_a_file_with_a_fixed_version_is_compared(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "file"
            path.write_bytes(b"data")
            for sha256, code in (("3a6eb0790f39ac87c94f3856b2dd2c5d110e6811602261a9a923d3bb23adc8b7", 0), ("0" * 64, 1)):
                done = subprocess.run(["bash", "-c", f". '{DATA}/recipes/lib/common.sh'\ncheck_sha256 '{path}' {sha256}"],
                                      capture_output=True, text=True, timeout=60)
                self.assertEqual(code, done.returncode, done.stdout + done.stderr)

    def test_another_failure_does_not_update_the_lists(self) -> None:
        result, calls = self.run_install_deb(broken=True)
        self.assertNotEqual(0, result.returncode)
        self.assertEqual(["install"], [call.split()[2] for call in calls])
        self.assertNotIn("finished", result.stdout)


APT_SIMULATION = """NOTE: This is only a simulation!
      apt-get needs root privileges for real execution.
Reading package lists...
Building dependency tree...
Reading state information...
The following packages will be REMOVED:
  ky-so-da-nang libccid libnss3-tools network-manager-openconnect opensc opensc-pkcs11 pcscd vgca-signer
0 upgraded, 0 newly installed, 8 to remove and 0 not upgraded.
Remv ky-so-da-nang [2026.11.02.1]
Remv libccid [1.5.5-1]
Remv libnss3-tools [2:3.98-1build1]
Remv network-manager-openconnect:amd64 [1.2.10-3build2]
Remv vgca-signer [1.0]
Remv opensc [0.25.0~rc1-1build2]
Remv opensc-pkcs11:amd64 [0.25.0~rc1-1build2]
Remv pcscd [2.0.3-1build1]
"""
TOKEN_PACKAGES = ("pcscd", "libccid", "opensc", "opensc-pkcs11", "libnss3-tools")


class RemovalGuardTests(unittest.TestCase):
    """Removing an app through apt-get also removes the software that needs its packages, without that software's own
    removal (Ký số đa năng's takes FlyGo's root certificate away): the helper refuses and names it. Packages apt
    installed only as dependencies may still go. Until App Center 0.5.0 the catalog had such an app, "Hỗ trợ USB
    token" (pcscd, libccid, OpenSC), which Ký số đa năng and VGCA_XeOnline need; the tests keep it as a stand-in. Ký số
    CaramOS, which took its place, is one package nothing depends on: removing it leaves the token packages alone."""

    def test_names_what_apt_get_would_remove_that_someone_installed_on_purpose(self) -> None:
        calls = []

        def run(args):
            calls.append(args)
            return {"apt-get": APT_SIMULATION, "apt-mark": "libccid\nnetwork-manager-openconnect\n"}[args[0]]

        self.assertEqual(["ky-so-da-nang", "vgca-signer"], helper.removed_along(TOKEN_PACKAGES, run))
        self.assertEqual(["apt-get", "-s"], calls[0][:2])
        self.assertEqual(list(TOKEN_PACKAGES), calls[0][calls[0].index("--") + 1:])

    def test_nothing_when_apt_get_removes_only_the_app_or_cannot_say(self) -> None:
        only = "Remv vlc [3.0.20-3build6]\nRemv vlc-plugin-base [3.0.20-3build6]\n"
        self.assertEqual([], helper.removed_along(("vlc", "vlc-plugin-base"), lambda args: only))
        self.assertEqual([], helper.removed_along(("vlc",), lambda args: ""))

    def run_remove(self, app_id: str, needed: list[str]) -> tuple[int, list[dict], list[list[str]]]:
        from dataclasses import replace

        from caramos_app_center.catalog import load_catalog

        catalog = load_catalog(DATA / "catalog.json", DATA / "recipes")
        catalog.apps["usb-token"] = replace(catalog.apps["caramos-ky-so"], id="usb-token", name="Hỗ trợ USB token",
                                            targets=TOKEN_PACKAGES, detect=None, caramos=False)
        stream = io.StringIO()
        runner = helper.Helper(catalog, DATA / "recipes", stream)
        runner.dpkg_interrupted = lambda: False
        runner.dependencies_broken = lambda: False
        runner.removed_along = lambda packages: needed
        calls = []

        def fake_stream(args, on_line, *, env=None, timeout=helper.RECIPE_TIMEOUT):
            calls.append(args)
            return 0

        with patch.object(helper, "_stream", side_effect=fake_stream):
            code = runner.run("remove", [app_id])
        return code, [json.loads(line) for line in stream.getvalue().splitlines()], calls

    def test_what_came_with_the_app_goes_and_older_leftovers_stay(self) -> None:
        """Removing VLC left 15 packages, GCompris its big data package (Xfce round 26/12/2026)."""

        from caramos_app_center.catalog import load_catalog

        old, both = "Remv old-lib [1]\n", "Remv old-lib [1]\nRemv vlc-data [3]\nRemv libvlc5 [3]\n"
        plan = "Remv vlc-data [3]\nRemv libvlc5 [3]\n"
        for before, left, going, removals in (
                (old, both, plan, [["vlc"], ["libvlc5", "vlc-data"]]), (old, old, "", [["vlc"]]), (old, "", "", [["vlc"]]),
                ("", both, plan + old, [["vlc"]]),                             # apt could not say what was left before
                (old, both, plan + "Remv nemo [6]\n", [["vlc"]]),              # something else would go with them
                (old, old + "Remv caramos-ota [1]\n", "Remv caramos-ota [1]\n", [["vlc"]])):   # a locked package
            answers = iter([before, left])
            stream = io.StringIO()
            runner = helper.Helper(load_catalog(DATA / "catalog.json", DATA / "recipes"), DATA / "recipes", stream)
            runner.dpkg_interrupted = runner.dependencies_broken = lambda: False
            runner.removed_along = lambda packages: []
            runner.query = lambda args, going=going: next(answers) if "autoremove" in args else going if "remove" in args else ""
            runner.read_packages = lambda: {name: Package(name, name, "1", "all", 1, False, "optional", "", "")
                                            for name in ("libvlc5", "vlc-data", "old-lib", "nemo", "caramos-ota")}
            runner.load_protected = lambda: load_protected(DATA / "protected.json")
            calls = []
            with patch.object(helper, "_stream", side_effect=lambda args, *_a, **_k: calls.append(args) or 0):
                self.assertEqual(helper.EXIT_OK, runner.run("remove", ["vlc"]))
            self.assertEqual(removals, [args[args.index("--") + 1:] for args in calls if "remove" in args])

    def test_a_slow_download_is_not_cut_off(self) -> None:
        """WPS Office's 641 MB (China) and 319 MB at 50 KB a second: the recipe was killed after an hour, its download ran
        on to its end, and only then the install failed."""

        self.assertGreater(helper.RECIPE_TIMEOUT, 641 * 1000 * 1000 / 50_000)

    def test_a_failure_says_a_full_disk_and_a_lost_connection(self) -> None:
        from caramos_app_center.catalog import load_catalog

        unreachable = "E: Failed to fetch http://archive.ubuntu.com/x.deb  Could not connect: Network is unreachable"
        for lines, code in ((["dpkg: error: failed to write: No space left on device"], "disk-full"),
                            (["E: You don't have enough free space in /var/cache/apt/archives/."], "disk-full"),
                            ([unreachable], "network"),
                            (["curl: (6) Could not resolve host: dl.example.org"], "network"),
                            (["curl: (28) Operation too slow. Less than 1024 bytes/sec transferred"], "network"),
                            # A source that is gone, or a download tried again, is not why it failed.
                            (["W: Failed to fetch http://gone.example  Could not resolve 'gone.example'"], None),
                            ([unreachable, *["Unpacking"] * 40], None),
                            (["Something else"], None)):
            stream = io.StringIO()
            runner = helper.Helper(load_catalog(DATA / "catalog.json", DATA / "recipes"), DATA / "recipes", stream)
            runner.dpkg_interrupted = runner.dependencies_broken = lambda: False
            runner.system_updates_running = lambda: False

            def fake_stream(args, on_line, **_kwargs):
                if "install" not in args:
                    return 0
                for line in lines:
                    on_line(line)
                return 100

            with self.subTest(lines[0]), patch.object(helper, "_stream", side_effect=fake_stream):
                runner.run("install", ["vlc"])
                done = next(event for event in map(json.loads, stream.getvalue().splitlines()) if event["event"] == "done")
                self.assertEqual((False, code), (done["ok"], done.get("code")))
        self.assertEqual("network", helper.trouble_of("Zalo could not be installed: <urlopen error [Errno 101] Network is unreachable>"))

    def test_usb_token_support_stays_while_the_signing_programs_need_it(self) -> None:
        code, events, calls = self.run_remove("usb-token", ["ky-so-da-nang", "vgca-signer"])
        self.assertEqual(helper.EXIT_FAILED, code)
        self.assertEqual([], calls)            # apt-get remove never ran
        done = next(event for event in events if event["event"] == "done")
        self.assertEqual(("needed-by", ["Ký số đa năng", "VGCA_XeOnline"]), (done["code"], done["packages"]))
        with patch.dict(os.environ, {"LANGUAGE": "en_US:en"}):
            self.assertEqual("Other software on this computer needs it: Ký số đa năng, VGCA_XeOnline. Remove that "
                             "software first.", problem.failure_text(done))

    def test_a_part_of_the_system_that_needs_it_is_not_for_the_user_to_remove(self) -> None:
        # A Linux Mint metapackage is not an app of the catalog: no "remove that software first".
        for needed, apps in ((["mint-meta-cinnamon"], []), (["ky-so-da-nang", "mint-meta-cinnamon"], ["Ký số đa năng"])):
            with self.subTest(needed=needed):
                code, events, calls = self.run_remove("usb-token", needed)
                self.assertEqual(helper.EXIT_FAILED, code)
                self.assertEqual([], calls)
                done = next(event for event in events if event["event"] == "done")
                self.assertEqual(("needed-by", apps, ["mint-meta-cinnamon"]),
                                 (done["code"], done["packages"], done["system"]))
                with patch.dict(os.environ, {"LANGUAGE": "en_US:en"}):
                    text = problem.failure_text(done)
                self.assertEqual("Another part of the system needs it (mint-meta-cinnamon), so the App Center does not "
                                 "remove it.", text)
                self.assertNotIn("Remove that", text)
        code, events, _calls = self.run_remove("usb-token", ["ky-so-da-nang"])
        self.assertNotIn("system", next(event for event in events if event["event"] == "done"))

    def test_otherwise_it_is_removed_as_before(self) -> None:
        code, events, calls = self.run_remove("usb-token", [])
        self.assertEqual(helper.EXIT_OK, code)
        self.assertEqual(list(TOKEN_PACKAGES), calls[0][calls[0].index("--") + 1:])
        self.assertIn("remove", calls[0])

    def test_removing_caramos_digital_signatures_leaves_the_token_packages(self) -> None:
        # Ký số đa năng and VGCA_XeOnline go on finding pcscd and OpenSC: apt-get is asked to remove one package.
        code, events, calls = self.run_remove("caramos-ky-so", [])
        self.assertEqual(helper.EXIT_OK, code)
        self.assertEqual(["caramos-ky-so"], calls[0][calls[0].index("--") + 1:])
        self.assertIn("remove", calls[0])


if __name__ == "__main__":
    unittest.main()
