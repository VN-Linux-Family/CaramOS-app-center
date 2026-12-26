"""The helper's verbs for packages, Flathub apps, recipes, services and the apt lists.

No root and no real commands: the Helper gets a fake _stream (what it would run), a fake query (the simulations and
questions it asks), and fake readers for the package database and the system's Flatpak apps."""

from __future__ import annotations

import contextlib
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
import xml.etree.ElementTree as ET
from datetime import datetime
from pathlib import Path
from unittest.mock import patch

from caramos_app_center import fake_helper, flatpak_ops, helper, helper_actions, history, protected
from caramos_app_center.catalog import load_catalog
from caramos_app_center.helper_actions import Request, parse_request
from caramos_app_center.pkgdb import Package

ROOT = Path(__file__).parents[1]
DATA = ROOT / "usr/share/caramos-app-center"
POLICY = ROOT / "usr/share/polkit-1/actions/net.vietnamlinuxfamily.caramos-app-center.policy"
CATALOG = load_catalog(DATA / "catalog.json", DATA / "recipes")
KERNEL = "6.8.0-50-generic"
LOCK = "DPkg::Lock::Timeout=600"
NO_LOCK_WAIT = "DPkg::Lock::Timeout=0"
KEEP_ORPHANS = "APT::Get::AutomaticRemove=false"
SIM_OK = "Reading package lists...\nBuilding dependency tree...\nReading state information...\n"
XML_LANG = "{http://www.w3.org/XML/1998/namespace}lang"


def pkg(key: str, version: str = "1.0-1") -> Package:
    name, _, arch = key.partition(":")
    return Package(name, name, version, arch or "amd64", 100, False, "optional", "misc", "")


INSTALLED = {key: pkg(key) for key in (
    "htop", "vim", "nginx", "nginx-common", "lightdm", "firefox", "wine32:i386", f"linux-image-{KERNEL}",
    "nvidia-driver-535", "caramos-ota", "cinnamon", "xfce4-panel")}


def sim(*args: str) -> tuple[str, ...]:
    """An apt-get simulation as the helper asks it (protected.APT_SIM)."""

    return ("apt-get", "-s", "-o", "Debug::NoLocking=1", "-o", "APT::Get::AutomaticRemove=false", *args)


def load_state(unit: str) -> tuple[str, ...]:
    return ("systemctl", "show", "-p", "LoadState", "--value", "--", unit)


def unit_names(unit: str) -> tuple[str, ...]:
    return ("systemctl", "show", "-p", "Names", "--value", "--", unit)


def unit_id(unit: str) -> tuple[str, ...]:
    return ("systemctl", "show", "--property=Id", "--value", "--", unit)


def file_state(unit: str) -> tuple[str, ...]:
    return ("systemctl", "show", "-p", "UnitFileState", "--value", "--", unit)


class FakeQuery:
    """The helper's simulations and questions, answered from a table; anything else fails ("", like detect._run)."""

    def __init__(self) -> None:
        self.answers: dict[tuple[str, ...], str] = {}
        self.calls: list[list[str]] = []

    def __call__(self, args: list[str]) -> str:
        self.calls.append(list(args))
        return self.answers.get(tuple(args), "")


class HelperCase(unittest.TestCase):
    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.tmp = Path(folder.name)
        self.history_file = self.tmp / "log" / "history.jsonl"
        self.extended_states = self.tmp / "extended_states"  # missing: apt marks nothing automatic
        self.packages = dict(INSTALLED)
        self.flatpaks: set[str] = set()
        self.unused: list[tuple[str, int]] = []
        self.query = FakeQuery()
        self.commands: list[list[str]] = []
        self.on_command = lambda args: ([], 0)
        patcher = patch.object(helper, "_stream", side_effect=self.fake_stream)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.stream = io.StringIO()

    def fake_stream(self, args, on_line, *, env=None, timeout=helper.RECIPE_TIMEOUT) -> int:
        self.assertEqual(helper.RECIPE_ENV, env)
        self.commands.append(list(args))
        lines, code = self.on_command(list(args))
        for line in lines:
            on_line(line)
        return code

    def make_helper(self) -> helper.Helper:
        self.stream = io.StringIO()
        run = helper.Helper(CATALOG, DATA / "recipes", self.stream)
        run.query = self.query
        run.read_packages = lambda: dict(self.packages)
        run.system_language = lambda: "vi"
        run.load_protected = lambda: protected.load_protected(DATA / "protected.json")
        run.kernel_release = lambda: KERNEL
        run.flatpak_apps = lambda: set(self.flatpaks)
        run.history_file = self.history_file
        run.extended_states = self.extended_states
        run.dpkg_interrupted = lambda: False
        run.dependencies_broken = lambda: False  # never the test machine's own apt-get check (helper.APT_CHECK)
        run.dpkg_locked = lambda: False
        run.repair_scripts = lambda: []
        run.installed_apps = lambda catalog: set()
        run.flathub_state = lambda: flatpak_ops.READY
        run.unused_runtimes = lambda: list(self.unused)
        return run

    def dispatch(self, *argv: str) -> int:
        return self.make_helper().dispatch(parse_request(list(argv)))

    def events(self) -> list[dict]:
        return [json.loads(line) for line in self.stream.getvalue().splitlines()]

    def done(self, item_id: str) -> dict:
        return next(event for event in self.events() if event["event"] == "done" and event["id"] == item_id)

    def logs(self, item_id: str) -> list[str]:
        return [event["line"] for event in self.events() if event["event"] == "log" and event["id"] == item_id]

    def records(self) -> list[dict]:
        return [{key: value for key, value in record.items() if key != "time"}
                for record in history.read_records(self.history_file)]

    def answer_unit(self, unit: str, state: str = "loaded", file: str = "enabled", own: str | None = None,
                    names: str = "") -> None:
        """What systemctl show says of a unit: its LoadState, its Names (the helper never asks), its Id (the unit
        itself unless `own` says otherwise) and its UnitFileState."""

        self.query.answers[load_state(unit)] = state + "\n"
        self.query.answers[unit_names(unit)] = (names or unit) + "\n"
        self.query.answers[unit_id(unit)] = (unit if own is None else own) + "\n"
        self.query.answers[file_state(unit)] = file + "\n"


class ParseTests(unittest.TestCase):
    def test_parse_request_new_verbs(self) -> None:
        accepted = {
            ("pkg-upgrade", "firefox"): Request("pkg-upgrade", ("firefox",)),
            ("flathub-update", "a.b.C", "d.e.F"): Request("flathub-update", ("a.b.C", "d.e.F")),
            ("service", "stop", "nginx.service"): Request("service", ("stop", "nginx.service")),
            ("service-log", "cups.service"): Request("service-log", ("cups.service",)),
            ("apt-refresh",): Request("apt-refresh", ()),
            ("apt-clean",): Request("apt-clean", ()),
            ("flatpak-unused", "runtime/org.freedesktop.Platform/x86_64/26.08"):
                Request("flatpak-unused", ("runtime/org.freedesktop.Platform/x86_64/26.08",)),
        }
        for argv, request in accepted.items():
            self.assertEqual(request, parse_request(list(argv)))
        rejected = (["pkg-remove", "-rf"], ["pkg-upgrade"], ["pkg-upgrade", *(f"pkg{n}" for n in range(2001))],
                    ["pkg-upgrade", "firefox", "firefox"], ["service", "stop", "../x.service"],
                    ["service", "poke", "x.service"], ["apt-refresh", "x"], ["flathub-update", "not_an_id"],
                    ["apt-clean", "x"], ["flatpak-unused"], ["flatpak-unused", "app/org.gimp.GIMP/x86_64/stable"],
                    ["flatpak-unused", "--force"])
        for argv in rejected:
            with self.assertRaises(helper.UsageError, msg=argv[:3]):
                parse_request(argv)
        self.assertEqual(2000, len(parse_request(["pkg-upgrade", *(f"pkg{n}" for n in range(2000))]).args))

    def test_old_verbs_unchanged(self) -> None:
        for argv in (["install", "vlc", "zoom"], ["remove", "vlc"], ["flathub-install", "org.gnome.Calculator"],
                     ["flathub-remove", "org.gnome.Calculator"]):
            action, ids = helper.parse_args(argv)
            self.assertEqual(Request(action, tuple(ids)), parse_request(argv))
        for argv in ([], ["purge", "vlc"], ["remove", "vlc", "zoom"], ["install", "../x"], ["install", "vlc", "vlc"],
                     ["install", *(f"app{n}" for n in range(41))], ["flathub-install", "--user"],
                     ["flathub-remove", "gimp"]):
            with self.assertRaises(helper.UsageError, msg=argv[:3]):
                parse_request(argv)
        # Several Flathub ids at once go to the new verb.
        self.assertEqual(Request("flathub-install", ("a.b.C", "d.e.F")),
                         parse_request(["flathub-install", "a.b.C", "d.e.F"]))

    def test_package_names_may_name_an_architecture(self) -> None:
        self.assertEqual(("wine32:i386", "libc6:i386"), parse_request(["pkg-remove", "wine32:i386", "libc6:i386"]).args)
        for name in ("wine32:", "wine32:i386:x", "wine32:I386", "-x", "a/b", "foo bar", "Foo", "a", "x\n"):
            with self.assertRaises(helper.UsageError, msg=name):
                parse_request(["pkg-remove", name])

    def test_unit_names(self) -> None:
        for unit in ("getty@tty1.service", "fstrim.timer", "a.service", "systemd-fsck@dev-disk-by\\x2duuid-1.service",
                     "x" * 248 + ".service"):
            self.assertEqual(Request("service-log", (unit,)), parse_request(["service-log", unit]))
        for unit in ("x.socket", "-x.service", "a b.service", "a/b.service", ".service", "x" * 249 + ".service",
                     "x.service\n", "*.service", "x.service.d"):
            with self.assertRaises(helper.UsageError, msg=unit):
                parse_request(["service", "stop", unit])

    def test_recipe_reinstall_takes_one_catalog_id(self) -> None:
        self.assertEqual(Request("recipe-reinstall", ("zalo-full",)), parse_request(["recipe-reinstall", "zalo-full"]))
        for argv in (["recipe-reinstall"], ["recipe-reinstall", "zalo-full", "zoom"], ["recipe-reinstall", "../zoom"]):
            with self.assertRaises(helper.UsageError, msg=argv):
                parse_request(argv)

    def test_batch_parses_the_import_grammar(self) -> None:
        # An imported list may name more catalog apps than MAX_APPS (the catalog has 50); the limit is the batch's.
        ids = sorted(CATALOG.apps)[:45]
        argv = ["batch", *(f"install={i}" for i in ids), "flathub-install=org.gimp.GIMP", "pkg-install=htop",
                "pkg-upgrade=htop"]
        self.assertEqual(Request("batch", tuple(argv[1:])), parse_request(argv))
        self.assertEqual([("install", ids), ("flathub-install", ["org.gimp.GIMP"]), ("pkg-install", ["htop"]),
                          ("pkg-upgrade", ["htop"])], helper_actions.batch_groups(helper_actions.batch_items(argv[1:])))

    def test_batch_rejects_unknown_verb_and_bad_values(self) -> None:
        for argv in (["batch", "pkg-remove=htop"], ["batch", "pkg-upgrade=-x"], ["batch", "install"], ["batch"],
                     ["batch", "=htop"], ["batch", "install=../x"], ["batch", "service=stop"],
                     ["batch", "pkg-install=htop", "pkg-install=htop"], ["batch", "flathub-update=not_an_id"],
                     ["batch", *(f"pkg-install=pkg{n}" for n in range(2001))]):
            with self.assertRaises(helper.UsageError, msg=argv[:3]):
                parse_request(argv)


class CommandTests(unittest.TestCase):
    def test_upgrade_has_only_upgrade_and_no_remove(self) -> None:
        base = helper.APT_BASE
        self.assertEqual([*base, "install", "--only-upgrade", "--no-remove", "--", "htop", "wine32:i386"],
                         helper_actions.apt_command("pkg-upgrade", ["htop", "wine32:i386"]))
        self.assertEqual([*base, "install", "--reinstall", "--no-remove", "--", "htop"],
                         helper_actions.apt_command("pkg-reinstall", ["htop"]))
        self.assertEqual([*base, "install", "--no-remove", "--", "htop"],
                         helper_actions.apt_command("pkg-install", ["htop"]))
        self.assertEqual([*helper.APT_REMOVE_BASE, "remove", "--", "htop"],
                         helper_actions.apt_command("pkg-remove", ["htop"]))

    def test_the_removal_waits_for_no_lock_and_keeps_old_orphans(self) -> None:
        # Final review F2 and F6: pkg-remove waited for the lock before its last simulation, so its run takes the lock
        # at once or fails; and a plain remove never takes the orphans that were there before, whatever apt.conf says.
        command = helper_actions.apt_command("pkg-remove", ["htop"])
        self.assertEqual(["-o", NO_LOCK_WAIT], command[command.index(NO_LOCK_WAIT) - 1:command.index(NO_LOCK_WAIT) + 1])
        self.assertIn(KEEP_ORPHANS, command)
        self.assertNotIn(LOCK, command)
        self.assertEqual(helper.APT_BASE[helper.APT_BASE.index(LOCK) + 1:],
                         helper.APT_REMOVE_BASE[helper.APT_REMOVE_BASE.index(KEEP_ORPHANS) + 1:])
        for verb in ("pkg-upgrade", "pkg-reinstall", "pkg-install"):
            self.assertNotIn(NO_LOCK_WAIT, helper_actions.apt_command(verb, ["htop"]), verb)
        self.assertIn(KEEP_ORPHANS, protected.APT_SIM)

    def test_service_and_journal_commands(self) -> None:
        self.assertEqual(["systemctl", "stop", "--", "nginx.service"],
                         helper_actions.service_command("stop", "nginx.service"))
        self.assertEqual(["journalctl", "-u", "cups.service", "-n", "200", "-o", "short-iso", "--no-pager"],
                         helper_actions.journal_command("cups.service"))

    def test_failure_code(self) -> None:
        lines = ["Reading package lists...", "Reinstallation of htop is not possible, it cannot be downloaded."]
        self.assertEqual("reinstall-unavailable", helper_actions.failure_code(lines))
        self.assertEqual("", helper_actions.failure_code(["E: Unable to locate package htop"]))
        # R49: a pinned version apt does not know.
        self.assertEqual("reinstall-unavailable",
                         helper_actions.failure_code(["E: Version '1.0-1' for 'htop' was not found"]))
        self.assertEqual(["wine32:i386"], helper_actions.reinstall_unavailable(
            ["E: Version '9.0' for 'wine32:i386' was not found"], ["htop", "wine32:i386"]))

    def test_query_answers_in_english_and_fails_closed(self) -> None:
        with patch.object(helper_actions.subprocess, "run",
                          return_value=subprocess.CompletedProcess([], 0, stdout="out\n", stderr="")) as run:
            self.assertEqual("out\n", helper_actions.query(["apt-cache", "policy", "--", "htop"]))
        self.assertEqual(helper.RECIPE_ENV, run.call_args.kwargs["env"])
        with patch.object(helper_actions.subprocess, "run",
                          return_value=subprocess.CompletedProcess([], 100, stdout="Reading package lists...\n")):
            self.assertEqual("", helper_actions.query(["apt-get", "-s", "install", "--", "x"]))
        for error in (subprocess.TimeoutExpired(["apt-get"], 1), FileNotFoundError("apt-get")):
            with patch.object(helper_actions.subprocess, "run", side_effect=error):
                self.assertEqual("", helper_actions.query(["apt-get"]))

    def test_split_no_remove(self) -> None:
        def runner(*clean: tuple[str, ...], installs: dict[tuple[str, ...], str] | None = None):
            """The clean simulations print SIM_OK and the Inst lines given for them; the others fail."""

            answers = {names: SIM_OK + (installs or {}).get(names, "") for names in clean}
            return lambda args: answers.get(tuple(args[args.index("--") + 1:]), "")

        def split(verb, pkgs, run):
            return helper_actions.split_no_remove(verb, pkgs, run, blocked=lambda name: name.startswith("linux-image-"))

        self.assertEqual((["aa", "bb"], {}), split("pkg-upgrade", ["aa", "bb"], runner(("aa", "bb"))))
        self.assertEqual((["aa"], {"bb": "would-remove"}), split("pkg-upgrade", ["aa", "bb"], runner(("aa",))))
        # Clean alone but not together (they conflict): no set of them was clean, so none goes.
        self.assertEqual(([], dict.fromkeys(["aa", "bb"], "would-remove")),
                         split("pkg-install", ["aa", "bb"], runner(("aa",), ("bb",))))
        self.assertEqual(([], dict.fromkeys(["aa", "bb", "cc"], "would-remove")),
                         split("pkg-install", ["aa", "bb", "cc"], runner(("aa",), ("cc",))))
        self.assertEqual((["aa", "cc"], {"bb": "would-remove"}),
                         split("pkg-install", ["aa", "bb", "cc"], runner(("aa",), ("cc",), ("aa", "cc"))))
        # R42b: what apt would install or upgrade along. Seen together, it refuses the group; alone, that package.
        kernel = "Inst linux-image-6.8.0-60-generic (6.8.0-60.63 Ubuntu:24.04/noble-updates [amd64])\n"
        self.assertEqual(([], dict.fromkeys(["aa", "bb"], "no-upgrade")),
                         split("pkg-upgrade", ["aa", "bb"], runner(("aa", "bb"), installs={("aa", "bb"): kernel})))
        self.assertEqual((["bb"], {"aa": "no-upgrade"}),
                         split("pkg-upgrade", ["aa", "bb"], runner(("aa",), ("bb",), installs={("aa",): kernel})))
        self.assertEqual(([], dict.fromkeys(["aa", "bb", "cc"], "no-upgrade") | {"cc": "would-remove"}),
                         split("pkg-upgrade", ["aa", "bb", "cc"],
                               runner(("aa",), ("bb",), ("aa", "bb"), installs={("aa", "bb"): kernel})))
        with self.assertRaises(ValueError):
            split("pkg-remove", ["aa"], runner())

    def test_protected_json_has_the_locks_of_the_rulings(self) -> None:
        locks = protected.load_protected(DATA / "protected.json")
        # R50: units that a person never starts or stops, and the root shell on tty9.
        for unit in ("debug-shell.service", "rescue.service", "emergency.service", "modprobe@drm.service",
                     "user@1000.service", "user-runtime-dir@1000.service", "getty@tty1.service",
                     "serial-getty@ttyS0.service", "autovt@tty2.service"):
            self.assertEqual("core", getattr(locks.service_lock(unit), "reason", None), unit)
        # R42b: kernels of every flavour and the NVIDIA modules built for them.
        for name in ("linux-oem-24.04b", "linux-lowlatency-hwe-24.04", "linux-virtual", "linux-hwe-6.11-tools-common",
                     "linux-objects-nvidia-535-6.8.0-50-generic", "linux-signatures-nvidia-6.8.0-50-generic"):
            self.assertTrue(locks.no_upgrade(name), name)
        self.assertFalse(locks.no_upgrade("linux-firmware"))

    def test_helper_lock_context_locks_every_desktop(self) -> None:
        locks = protected.load_protected(DATA / "protected.json")
        ctx = helper_actions.lock_context(INSTALLED, locks, KERNEL)
        self.assertEqual((KERNEL, KERNEL), (ctx.running_kernel, ctx.newest_kernel))
        self.assertLessEqual({"cinnamon", "mint-meta-cinnamon", "xfce4-panel", "mint-meta-xfce"},
                             set(ctx.session_metas))
        data = json.loads((DATA / "protected.json").read_text(encoding="utf-8"))
        self.assertEqual(tuple(data["session"]), helper_actions.SESSION_DESKTOPS)
        # Ruling R62: one rule for the helper, the window's removal plan and the scan's lock marks.
        self.assertIs(protected.lock_context, helper_actions.lock_context)
        self.assertIs(protected.SESSION_DESKTOPS, helper_actions.SESSION_DESKTOPS)
        self.assertEqual(Path("/usr/share/caramos-app-center/protected.json"), protected.PROTECTED_FILE)

    def test_every_recipe_has_a_reinstall_decision(self) -> None:
        recipes = {path.name for path in (DATA / "recipes").iterdir() if path.is_file()}
        self.assertEqual(recipes, set(helper_actions.REINSTALL_STEPS))
        for steps in helper_actions.REINSTALL_STEPS.values():
            self.assertIn(steps, (("install",), ("remove", "install")))


class PackageVerbTests(HelperCase):
    def test_every_apt_command_waits_for_the_lock(self) -> None:
        # pkg-remove waits before its last simulation instead (test_remove_waits_for_the_lock_then_checks_then_removes).
        for verb in helper_actions.PACKAGE_VERBS:
            self.assertIn(NO_LOCK_WAIT if verb == "pkg-remove" else LOCK, helper_actions.apt_command(verb, ["htop"]))
        self.query.answers[sim("install", "--only-upgrade", "--no-remove", "--", "htop")] = SIM_OK
        self.query.answers[sim("install", "--no-remove", "--", "htop")] = SIM_OK
        self.query.answers[("apt-cache", "policy", "--", "htop")] = "htop:\n  Installed: 1\n  Candidate: 2\n"
        self.query.answers[sim("remove", "--", "htop")] = SIM_OK + "Remv htop [1.0-1]\n"
        self.extended_states.write_text("Package: htop\nArchitecture: amd64\nAuto-Installed: 1\n", encoding="utf-8")

        def run(args):  # the reinstall takes htop's automatic mark away: apt-mark sets it back
            if "--reinstall" in args:
                self.extended_states.write_text("", encoding="utf-8")
            return [], 0

        self.on_command = run
        for argv in (["pkg-upgrade", "htop"], ["pkg-reinstall", "htop"], ["pkg-install", "htop"],
                     ["pkg-remove", "htop"], ["apt-refresh"]):
            self.assertEqual(helper.EXIT_OK, self.dispatch(*argv), argv)
        apt = [command for command in self.commands if command[0] == "apt-get"]
        self.assertEqual(8, len(apt))  # an update and the action for the first three, the removal, the refresh
        marks = [command for command in self.commands if command[0] == "apt-mark"]
        self.assertEqual(1, len(marks))
        for command in apt + marks:
            self.assertIn(NO_LOCK_WAIT if "remove" in command else LOCK, command)

    def test_upgrade_runs_the_command_and_reports_each_package(self) -> None:
        self.query.answers[sim("install", "--only-upgrade", "--no-remove", "--", "htop", "wine32:i386")] = SIM_OK
        self.assertEqual(helper.EXIT_OK, self.dispatch("pkg-upgrade", "htop", "wine32:i386"))
        self.assertEqual([["apt-get", "-o", LOCK, "update"],
                          helper_actions.apt_command("pkg-upgrade", ["htop", "wine32:i386"])], self.commands)
        events = self.events()
        self.assertEqual({"event": "start", "id": "packages", "index": 1, "total": 1, "action": "pkg-upgrade"},
                         events[0])
        self.assertEqual({"event": "done", "id": "htop", "ok": True}, self.done("htop"))
        self.assertEqual({"event": "done", "id": "wine32:i386", "ok": True}, self.done("wine32:i386"))
        self.assertEqual({"event": "finished", "ok": True, "failed": []}, events[-1])
        self.assertEqual([{"action": "pkg-upgrade", "items": ["htop", "wine32:i386"], "ok": True}], self.records())

    def test_upgrade_refuses_kernel(self) -> None:
        kernel = f"linux-image-{KERNEL}"
        self.query.answers[sim("install", "--only-upgrade", "--no-remove", "--", kernel)] = SIM_OK
        self.assertEqual(helper.EXIT_FAILED, self.dispatch("pkg-upgrade", kernel))
        self.assertEqual("no-upgrade", self.done(kernel)["code"])
        self.assertFalse(self.done(kernel)["ok"])
        self.assertFalse(any("--only-upgrade" in command for command in self.commands))

    def test_upgrade_and_install_refuse_drivers_and_update_center_packages(self) -> None:
        for argv in (["pkg-upgrade", "nvidia-driver-535"], ["pkg-upgrade", "caramos-ota"],
                     ["pkg-install", "caramos-app-center"], ["pkg-install", "nvidia-driver-580"],
                     ["pkg-install", "linux-oem-24.04b"], ["batch", "pkg-install=linux-image-generic-hwe-24.04"]):
            self.commands.clear()
            self.assertEqual(helper.EXIT_FAILED, self.dispatch(*argv), argv)
            name = argv[1].partition("=")[2] or argv[1]
            self.assertEqual("no-upgrade", self.done(name)["code"], argv)
            self.assertFalse(any("--no-remove" in command for command in self.commands), argv)

    def test_upgrade_drops_packages_that_would_remove(self) -> None:
        # Together they fail; alone, htop is clean and vim is not.
        self.query.answers[sim("install", "--only-upgrade", "--no-remove", "--", "htop")] = SIM_OK
        self.assertEqual(helper.EXIT_FAILED, self.dispatch("pkg-upgrade", "htop", "vim"))
        self.assertIn(helper_actions.apt_command("pkg-upgrade", ["htop"]), self.commands)
        self.assertNotIn("vim", self.commands[-1])
        self.assertEqual({"event": "done", "id": "htop", "ok": True}, self.done("htop"))
        self.assertEqual(("would-remove", False), (self.done("vim")["code"], self.done("vim")["ok"]))
        self.assertEqual({"event": "finished", "ok": False, "failed": ["vim"]}, self.events()[-1])

    def test_upgrade_and_install_refuse_what_apt_would_pull_in(self) -> None:
        # R42b: the Inst lines of the --no-remove simulation. Together, one of them refuses the whole group.
        kernel = "Inst linux-image-6.8.0-60-generic (6.8.0-60.63 Ubuntu:24.04/noble-updates [amd64])\n"
        self.query.answers[sim("install", "--only-upgrade", "--no-remove", "--", "htop", "vim")] = (
            SIM_OK + "Inst htop [1.0-1] (2.0-1 Ubuntu:24.04/noble-updates [amd64])\n" + kernel)
        self.assertEqual(helper.EXIT_FAILED, self.dispatch("pkg-upgrade", "htop", "vim"))
        for name in ("htop", "vim"):
            self.assertEqual(("no-upgrade", False), (self.done(name)["code"], self.done(name)["ok"]), name)
        self.query.answers[("apt-cache", "policy", "--", "caramos-tools")] = (
            "caramos-tools:\n  Installed: (none)\n  Candidate: 1.0\n")
        self.query.answers[sim("install", "--no-remove", "--", "caramos-tools")] = (
            SIM_OK + "Inst caramos-tools (1.0 CaramOS:noble [all])\n"
            "Inst caramos-ota [1.5.4.4] (1.5.5 CaramOS:noble [all])\n")
        self.assertEqual(helper.EXIT_FAILED, self.dispatch("batch", "pkg-install=caramos-tools"))
        self.assertEqual("no-upgrade", self.done("caramos-tools")["code"])
        self.assertFalse(any("--no-remove" in command for command in self.commands))

    def test_libreoffice_brings_its_look_and_its_vietnamese(self) -> None:
        # Ubuntu's libreoffice-writer alone is grey and English.
        writer, gtk3, words = "libreoffice-writer", "libreoffice-gtk3", "libreoffice-l10n-vi"
        candidate = "{}:\n  Installed: (none)\n  Candidate: 1\n".format
        self.query.answers[("apt-cache", "policy", "--", writer)] = candidate(writer)
        self.query.answers[("apt-cache", "policy", "--", gtk3, words)] = candidate(gtk3) + candidate(words)
        self.query.answers[sim("install", "--no-remove", "--", writer)] = SIM_OK
        self.assertEqual(helper.EXIT_OK, self.dispatch("pkg-install", writer))
        self.assertEqual(helper_actions.apt_command("pkg-install", [writer]), self.commands[-1])  # they do not fit: alone
        self.query.answers[sim("install", "--no-remove", "--", writer, gtk3, words)] = SIM_OK
        self.assertEqual(helper.EXIT_OK, self.dispatch("pkg-install", writer))
        self.assertEqual(helper_actions.apt_command("pkg-install", [writer, gtk3, words]), self.commands[-1])
        self.assertEqual([writer], [event["id"] for event in self.events()
                                    if event["event"] == "done" and event["id"].startswith("libre")])
        self.assertEqual([], helper_actions.companions(["htop"], {}, self.query, "vi"))

    def test_the_language_of_the_computer(self) -> None:
        path = self.tmp / "locale"
        self.assertEqual("", helper_actions.system_language(path))
        for text, language in (('LANG="vi_VN.UTF-8"\nLC_TIME="en_US.UTF-8"\n', "vi"), ("LANG=vi_VN\n", "vi"),
                               ("LANG=en_US.UTF-8\n", ""), ("LANG=C.UTF-8\n", ""), ("LC_ALL=vi_VN\n", "")):
            path.write_text(text, encoding="utf-8")
            self.assertEqual(language, helper_actions.system_language(path), text)

    def test_only_the_package_that_pulls_in_a_kernel_is_left_out(self) -> None:
        self.query.answers[sim("install", "--only-upgrade", "--no-remove", "--", "htop")] = (
            SIM_OK + "Inst linux-modules-6.8.0-60-generic (6.8.0-60.63 Ubuntu:24.04/noble-updates [amd64])\n")
        self.query.answers[sim("install", "--only-upgrade", "--no-remove", "--", "vim")] = SIM_OK
        self.assertEqual(helper.EXIT_FAILED, self.dispatch("pkg-upgrade", "htop", "vim"))
        self.assertEqual("no-upgrade", self.done("htop")["code"])
        self.assertEqual({"event": "done", "id": "vim", "ok": True}, self.done("vim"))
        self.assertEqual(helper_actions.apt_command("pkg-upgrade", ["vim"]), self.commands[-1])

    def test_apt_name_forms_are_refused_before_anything_runs(self) -> None:
        # apt-get reads a trailing + or - of a name it does not know as install or remove, and other forms as patterns
        # or "any architecture": every verb runs only names that are exactly the computer's packages.
        self.query.answers[sim("remove", "--", "lightdm+")] = (
            SIM_OK + "Inst lightdm (1.30.0-0ubuntu14 Ubuntu:24.04/noble [amd64])\n")
        self.query.answers[("apt-cache", "policy", "--", "htop:any")] = (
            "htop:\n  Installed: 1.0-1\n  Candidate: 1.0-1\n")
        for argv, code in ((["pkg-remove", "lightdm+"], "simulation-failed"),
                           (["pkg-install", "firefox-"], "not-available"),
                           (["pkg-upgrade", "lib.+"], "not-installed"), (["pkg-upgrade", "htop:any"], "not-installed"),
                           (["pkg-install", "htop:any"], "not-available"),
                           (["pkg-remove", "htop:any"], "simulation-failed")):
            self.commands.clear()
            self.assertEqual(helper.EXIT_FAILED, self.dispatch(*argv), argv)
            self.assertEqual(code, self.done(argv[1])["code"], argv)
            self.assertEqual([], self.commands, argv)

    def test_a_foreign_copy_is_removed_only_by_its_exact_name(self) -> None:
        self.query.answers[sim("remove", "--", "wine32")] = SIM_OK + "Remv wine32:i386 [1.0-1]\n"
        self.query.answers[sim("remove", "--", "wine32:i386")] = SIM_OK + "Remv wine32:i386 [1.0-1]\n"
        self.assertEqual(helper.EXIT_FAILED, self.dispatch("pkg-remove", "wine32"))
        self.assertEqual("simulation-failed", self.done("wine32")["code"])
        self.assertEqual([], self.commands)
        self.assertEqual(helper.EXIT_OK, self.dispatch("pkg-remove", "wine32:i386"))
        self.assertEqual([[*helper.APT_REMOVE_BASE, "remove", "--", "wine32:i386"]], self.commands)

    def test_upgrade_of_a_package_that_is_gone_is_refused(self) -> None:
        self.assertEqual(helper.EXIT_FAILED, self.dispatch("pkg-upgrade", "htop", "gone"))
        self.assertEqual("not-installed", self.done("gone")["code"])
        self.assertFalse(any("--only-upgrade" in command for command in self.commands))

    def test_install_refuses_packages_without_a_candidate(self) -> None:
        self.query.answers[sim("install", "--no-remove", "--", "htop", "virtual-mta", "nosuch")] = SIM_OK
        self.query.answers[("apt-cache", "policy", "--", "htop", "virtual-mta", "nosuch")] = (
            "htop:\n  Installed: (none)\n  Candidate: 3.3.0-4build1\n  Version table:\n"
            "virtual-mta:\n  Installed: (none)\n  Candidate: (none)\n  Version table:\n")
        self.assertEqual(helper.EXIT_FAILED, self.dispatch("pkg-install", "htop", "virtual-mta", "nosuch"))
        self.assertEqual("not-available", self.done("nosuch")["code"])
        self.assertFalse(any("--no-remove" in command for command in self.commands))
        self.query.answers[("apt-cache", "policy", "--", "htop", "wine32:i386")] = (
            "htop:\n  Installed: (none)\n  Candidate: 3.3.0-4build1\n"
            "wine32:i386:\n  Installed: (none)\n  Candidate: 9.0~repack-4build3\n")
        self.query.answers[sim("install", "--no-remove", "--", "htop", "wine32:i386")] = SIM_OK
        self.assertEqual(helper.EXIT_OK, self.dispatch("pkg-install", "htop", "wine32:i386"))
        self.assertEqual(helper_actions.apt_command("pkg-install", ["htop", "wine32:i386"]), self.commands[-1])

    def test_reinstall_unavailable_maps_code(self) -> None:
        def reinstall(args):
            if "--reinstall" in args:  # apt-get says so and exits 0
                return ["Reinstallation of htop is not possible, it cannot be downloaded."], 0
            return [], 0

        self.on_command = reinstall
        self.assertEqual(helper.EXIT_FAILED, self.dispatch("pkg-reinstall", "htop", "vim"))
        self.assertEqual(("reinstall-unavailable", False), (self.done("htop")["code"], self.done("htop")["ok"]))
        self.assertEqual({"event": "done", "id": "vim", "ok": True}, self.done("vim"))

    def test_reinstall_refuses_what_is_not_installed(self) -> None:
        # apt-get install --reinstall would install it.
        self.assertEqual(helper.EXIT_FAILED, self.dispatch("pkg-reinstall", "notinstalled"))
        self.assertEqual("not-installed", self.done("notinstalled")["code"])
        self.assertFalse(any("--reinstall" in command for command in self.commands))

    def test_reinstall_pins_the_installed_version(self) -> None:
        # R49: apt-get install --reinstall takes a newer candidate when there is one, so the installed version is named.
        self.packages["htop"] = pkg("htop", "3.3.0-4build1")
        self.packages["wine32:i386"] = pkg("wine32:i386", "9.0~repack-4build3")

        def apt(args):  # apt takes the newer candidate of a name without a version
            if "--reinstall" in args and "htop" in args:
                self.packages["htop"] = pkg("htop", "3.4.0-1")
            return [], 0

        self.on_command = apt
        self.assertEqual(helper.EXIT_OK, self.dispatch("pkg-reinstall", "htop", "wine32:i386"))
        self.assertEqual(
            helper_actions.apt_command("pkg-reinstall", ["htop=3.3.0-4build1", "wine32:i386=9.0~repack-4build3"]),
            self.commands[-1])
        self.assertEqual("3.3.0-4build1", self.packages["htop"].version)
        self.assertEqual({"event": "done", "id": "wine32:i386", "ok": True}, self.done("wine32:i386"))

    def test_a_reinstall_of_a_version_apt_does_not_know_maps_code(self) -> None:
        def reinstall(args):
            if "--reinstall" not in args:
                return [], 0
            return ["E: Version '1.0-1' for 'htop' was not found"], 100

        self.on_command = reinstall
        self.assertEqual(helper.EXIT_FAILED, self.dispatch("pkg-reinstall", "htop", "vim"))
        self.assertEqual(("reinstall-unavailable", False), (self.done("htop")["code"], self.done("htop")["ok"]))
        self.assertEqual({"event": "done", "id": "vim", "ok": False, "error": "apt-get reinstall failed"},
                         self.done("vim"))

    def test_failed_run_counts_packages_apt_still_did(self) -> None:
        # dpkg cannot finish an NVIDIA package (ticket H-1094): apt-get fails, but htop was upgraded.
        self.query.answers[sim("install", "--only-upgrade", "--no-remove", "--", "htop", "vim")] = SIM_OK

        def upgrade(args):
            if "--only-upgrade" not in args:
                return [], 0
            self.packages["htop"] = pkg("htop", "2.0-1")
            return ["Setting up htop (2.0-1) ...", "Errors were encountered while processing:", " nvidia-dkms-470",
                    "E: Sub-process /usr/bin/dpkg returned an error code (1)"], 100

        self.on_command = upgrade
        self.assertEqual(helper.EXIT_FAILED, self.dispatch("pkg-upgrade", "htop", "vim"))
        self.assertEqual({"event": "done", "id": "htop", "ok": True}, self.done("htop"))
        vim = self.done("vim")
        self.assertEqual(("broken-packages", ["nvidia-dkms-470"]), (vim["code"], vim["packages"]))
        self.assertIn("dpkg could not finish other packages: nvidia-dkms-470", self.logs("packages"))

    def test_reinstall_unavailable_on_a_failed_run_too(self) -> None:
        def reinstall(args):
            if "--reinstall" not in args:
                return [], 0
            return ["Reinstallation of htop is not possible, it cannot be downloaded.",
                    "E: Failed to fetch http://archive.ubuntu.com/ubuntu/pool/main/v/vim/vim_1.0-1_amd64.deb"], 100

        self.on_command = reinstall
        self.assertEqual(helper.EXIT_FAILED, self.dispatch("pkg-reinstall", "htop", "vim"))
        self.assertEqual("reinstall-unavailable", self.done("htop")["code"])
        self.assertEqual({"event": "done", "id": "vim", "ok": False, "error": "apt-get reinstall failed"},
                         self.done("vim"))

    def test_a_failed_removal_counts_nothing_when_the_package_list_cannot_be_read(self) -> None:
        self.query.answers[sim("remove", "--", "nginx")] = SIM_OK + "Remv nginx [1.0-1]\n"

        def remove(args):
            self.packages.clear()  # dpkg-query answers nothing
            return ["E: Sub-process /usr/bin/dpkg returned an error code (1)"], 100

        self.on_command = remove
        self.assertEqual(helper.EXIT_FAILED, self.dispatch("pkg-remove", "nginx"))
        self.assertFalse(self.done("nginx")["ok"])

    def test_package_install_waits_for_debconf_and_tries_again(self) -> None:
        self.query.answers[sim("install", "--no-remove", "--", "htop")] = SIM_OK
        self.query.answers[("apt-cache", "policy", "--", "htop")] = "htop:\n  Installed: (none)\n  Candidate: 3\n"
        tries = []

        def install(args):
            if "--no-remove" not in args:
                return [], 0
            tries.append(1)
            if len(tries) == 1:
                return ["debconf: DbDriver \"config\": /var/cache/debconf/config.dat is locked by another process"], 100
            return [], 0

        self.on_command = install
        run = self.make_helper()
        states = iter([True, False])
        run.debconf_locked = lambda: next(states, False)
        run.debconf_wait = 60
        with patch.object(helper, "DEBCONF_POLL", 0.01):
            self.assertEqual(helper.EXIT_OK, run.dispatch(parse_request(["pkg-install", "htop"])))
        self.assertEqual(2, len(tries))
        self.assertIn("debconf is free again; trying once more", self.logs("packages"))

    def test_remove_refused_when_locked(self) -> None:
        self.query.answers[sim("remove", "--", "nginx")] = SIM_OK + "Remv nginx [1.0-1]\nRemv lightdm [1.0-1]\n"
        self.assertEqual(helper.EXIT_FAILED, self.dispatch("pkg-remove", "nginx"))
        self.assertEqual(("locked", False), (self.done("nginx")["code"], self.done("nginx")["ok"]))
        self.assertEqual([], self.commands)

    def test_remove_refused_when_changed(self) -> None:
        self.query.answers[sim("remove", "--", "nginx")] = SIM_OK + "Remv nginx [1.0-1]\nRemv nginx-common [1.0-1]\n"
        self.assertEqual(helper.EXIT_FAILED, self.dispatch("pkg-remove", "nginx"))
        self.assertEqual("changed", self.done("nginx")["code"])
        self.assertEqual([], self.commands)

    def test_remove_refused_when_simulation_fails(self) -> None:
        # The simulation prints nothing (apt-get failed, or the lists are locked): never remove blind.
        self.assertEqual(helper.EXIT_FAILED, self.dispatch("pkg-remove", "nginx", "nginx-common"))
        for name in ("nginx", "nginx-common"):
            self.assertEqual(("simulation-failed", False), (self.done(name)["code"], self.done(name)["ok"]))
        self.assertEqual([], self.commands)
        self.assertEqual([sim("remove", "--", "nginx", "nginx-common")], [tuple(call) for call in self.query.calls])
        self.assertEqual([{"action": "pkg-remove", "items": ["nginx", "nginx-common"], "ok": False}], self.records())

    def test_remove_refuses_the_other_desktop_too(self) -> None:
        # The helper has no desktop session to ask: both desktops' session packages stay locked.
        self.query.answers[sim("remove", "--", "xfce4-panel")] = SIM_OK + "Remv xfce4-panel [1.0-1]\n"
        self.assertEqual(helper.EXIT_FAILED, self.dispatch("pkg-remove", "xfce4-panel"))
        self.assertEqual("locked", self.done("xfce4-panel")["code"])

    def test_remove_refuses_what_takes_the_kernel_metapackage(self) -> None:
        # Without it the computer gets no new kernels: removing it, or anything that takes it along, is refused.
        self.packages["linux-generic-hwe-24.04"] = pkg("linux-generic-hwe-24.04")
        self.query.answers[sim("remove", "--", "htop")] = (
            SIM_OK + "Remv htop [1.0-1]\nRemv linux-generic-hwe-24.04 [6.14.0.37.37]\n")
        self.query.answers[sim("remove", "--", "linux-generic-hwe-24.04")] = (
            SIM_OK + "Remv linux-generic-hwe-24.04 [6.14.0.37.37]\n")
        for name in ("htop", "linux-generic-hwe-24.04"):
            self.assertEqual(helper.EXIT_FAILED, self.dispatch("pkg-remove", name), name)
            self.assertEqual("locked", self.done(name)["code"], name)
        self.assertEqual([], self.commands)

    def test_remove_runs_exact_list(self) -> None:
        self.query.answers[sim("remove", "--", "nginx", "nginx-common")] = (
            SIM_OK + "Remv nginx [1.0-1]\nRemv nginx-common [1.0-1]\n")
        self.assertEqual(helper.EXIT_OK, self.dispatch("pkg-remove", "nginx", "nginx-common"))
        self.assertEqual([[*helper.APT_REMOVE_BASE, "remove", "--", "nginx", "nginx-common"]], self.commands)
        self.assertEqual({"event": "done", "id": "nginx-common", "ok": True}, self.done("nginx-common"))

    def ordered_helper(self, order: list[str], locked: list[bool]) -> helper.Helper:
        """A Helper that writes down, in order, each look at the dpkg lock ("lock", while `locked` gives True), each
        read of the package database ("read"), each simulation ("simulate") and each command it runs ("run")."""

        run = self.make_helper()
        answers = iter(locked)

        def dpkg_locked() -> bool:
            order.append("lock")
            return next(answers, False)

        def read_packages() -> dict:
            order.append("read")
            return dict(self.packages)

        def query(args: list[str]) -> str:
            order.append("simulate")
            return self.query(args)

        def command(args: list[str]):
            order.append("run")
            return [], 0

        run.dpkg_locked, run.read_packages, run.query = dpkg_locked, read_packages, query
        self.on_command = command
        return run

    def test_remove_waits_for_the_lock_then_checks_then_removes(self) -> None:
        # Final review F2 (spec 7.7 step 4): another program holds the dpkg lock; the helper waits for it, then reads
        # the package database, simulates, and removes at once without waiting for the lock again.
        self.query.answers[sim("remove", "--", "nginx")] = SIM_OK + "Remv nginx [1.0-1]\n"
        order: list[str] = []
        run = self.ordered_helper(order, [True, True, False])
        with patch.object(helper, "DPKG_LOCK_POLL", 0.01):
            self.assertEqual(helper.EXIT_OK, run.dispatch(parse_request(["pkg-remove", "nginx"])))
        self.assertEqual(["lock", "lock", "lock", "read", "simulate", "run"], order)
        self.assertEqual([[*helper.APT_REMOVE_BASE, "remove", "--", "nginx"]], self.commands)
        self.assertIn(NO_LOCK_WAIT, self.commands[0])
        self.assertEqual([helper.DPKG_LOCK_WAITING], self.logs("packages"))
        self.assertTrue(helper.DPKG_LOCK_WAITING.startswith("Waiting for cache lock"))   # the window's waiting words

    def test_what_changed_while_the_helper_waited_is_refused(self) -> None:
        # The other program installed something meanwhile: the simulation after the wait no longer matches the
        # window's plan, so nothing runs.
        self.query.answers[sim("remove", "--", "nginx")] = SIM_OK + "Remv nginx [1.0-1]\nRemv nginx-common [1.0-1]\n"
        order: list[str] = []
        run = self.ordered_helper(order, [True, False])
        with patch.object(helper, "DPKG_LOCK_POLL", 0.01):
            self.assertEqual(helper.EXIT_FAILED, run.dispatch(parse_request(["pkg-remove", "nginx"])))
        self.assertEqual(("changed", False), (self.done("nginx")["code"], self.done("nginx")["ok"]))
        self.assertEqual(["lock", "lock", "read", "simulate"], order)
        self.assertEqual([], self.commands)

    def test_a_lock_that_stays_taken_is_busy_and_runs_nothing(self) -> None:
        order: list[str] = []
        run = self.ordered_helper(order, [True] * 1000)
        run.dpkg_lock_wait = 0.05
        with patch.object(helper, "DPKG_LOCK_POLL", 0.01):
            self.assertEqual(helper.EXIT_FAILED, run.dispatch(parse_request(["pkg-remove", "nginx"])))
        self.assertEqual(("busy", False), (self.done("nginx")["code"], self.done("nginx")["ok"]))
        self.assertEqual({"lock"}, set(order))
        self.assertEqual([], self.commands)

    def test_the_other_verbs_do_not_look_at_the_lock(self) -> None:
        # apt-get waits for the lock itself there (APT_LOCK_WAIT).
        self.query.answers[sim("install", "--only-upgrade", "--no-remove", "--", "htop")] = SIM_OK
        order: list[str] = []
        run = self.ordered_helper(order, [True])
        self.assertEqual(helper.EXIT_OK, run.dispatch(parse_request(["pkg-upgrade", "htop"])))
        self.assertNotIn("lock", order)

    def test_reinstall_refuses_kernels_drivers_and_update_center_packages(self) -> None:
        # Final review F7: the same check as pkg-upgrade (no_upgrade_patterns, update_center), before anything runs.
        for name in (f"linux-image-{KERNEL}", "nvidia-driver-535", "caramos-ota"):
            self.commands.clear()
            self.assertEqual(helper.EXIT_FAILED, self.dispatch("pkg-reinstall", name), name)
            self.assertEqual(("no-upgrade", False), (self.done(name)["code"], self.done(name)["ok"]), name)
            self.assertEqual([], self.commands, name)
        self.assertEqual(helper.EXIT_OK, self.dispatch("pkg-reinstall", "htop"))


class DpkgLockTests(unittest.TestCase):
    """helper.dpkg_locked against a real lock file, held by another process the way apt holds it (fcntl)."""

    def test_a_lock_another_process_holds_is_seen_and_left_alone(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "lock-frontend"
            path.write_bytes(b"")
            self.assertFalse(helper.dpkg_locked(path))
            holder = ("import fcntl, os, sys\nfd = os.open(sys.argv[1], os.O_RDWR)\nfcntl.lockf(fd, fcntl.LOCK_EX)\n"
                      "print('held', flush=True)\nsys.stdin.read()\n")
            with subprocess.Popen([sys.executable, "-c", holder, str(path)], stdin=subprocess.PIPE,
                                  stdout=subprocess.PIPE, text=True) as process:
                self.assertEqual("held\n", process.stdout.readline())
                self.assertTrue(helper.dpkg_locked(path))
                self.assertTrue(helper.dpkg_locked(path))   # asking took nothing away from the holder
                process.stdin.close()
                process.wait(10)
                process.stdout.close()
            self.assertFalse(helper.dpkg_locked(path))

    def test_a_missing_lock_file_is_free(self) -> None:
        self.assertFalse(helper.dpkg_locked(Path("/nonexistent/caramos/lock-frontend")))


class AutoMarkTests(HelperCase):
    """pkg-upgrade and pkg-reinstall keep apt's automatic marks (ruling R46): apt-get install can clear them, and the
    inventory would then show libraries as installed by the user."""

    def auto(self, *keys: str) -> None:
        """apt's extended_states with these packages marked automatic (name:arch for another architecture)."""

        stanzas = []
        for key in keys:
            name, _, arch = key.partition(":")
            stanzas.append(f"Package: {name}\nArchitecture: {arch or 'amd64'}\nAuto-Installed: 1\n")
        self.extended_states.write_text("\n".join(stanzas), encoding="utf-8")

    def apt_clears(self, *keys_left: str, code: int = 0, mark=([], 0)):
        """The fake commands: the apt-get run leaves only keys_left automatic; apt-mark answers mark."""

        def on_command(args):
            if args[0] == "apt-mark":
                return mark
            if "--only-upgrade" in args or "--reinstall" in args or "--no-remove" in args:
                self.auto(*keys_left)
                return [], code
            return [], 0

        return on_command

    def marks(self) -> list[list[str]]:
        return [command for command in self.commands if command[0] == "apt-mark"]

    def test_a_lost_mark_is_set_back(self) -> None:
        self.auto("htop", "wine32:i386", "libfoo")
        self.query.answers[sim("install", "--only-upgrade", "--no-remove", "--", "htop", "wine32:i386")] = SIM_OK
        self.on_command = self.apt_clears("libfoo")
        self.assertEqual(helper.EXIT_OK, self.dispatch("pkg-upgrade", "htop", "wine32:i386"))
        self.assertEqual([["apt-mark", "-o", LOCK, "auto", "--", "htop", "wine32:i386"]], self.marks())
        self.assertEqual(self.commands[-1], self.marks()[0])  # after the apt-get run
        self.assertEqual({"event": "done", "id": "htop", "ok": True}, self.done("htop"))

    def test_no_lost_mark_runs_no_apt_mark(self) -> None:
        self.auto("htop")
        self.query.answers[sim("install", "--only-upgrade", "--no-remove", "--", "htop")] = SIM_OK
        self.on_command = self.apt_clears("htop")
        self.assertEqual(helper.EXIT_OK, self.dispatch("pkg-upgrade", "htop"))
        self.assertEqual([], self.marks())

    def test_a_manual_package_is_never_marked_auto(self) -> None:
        self.auto("htop")  # vim is manual
        self.query.answers[sim("install", "--only-upgrade", "--no-remove", "--", "htop", "vim")] = SIM_OK
        self.on_command = self.apt_clears()
        self.assertEqual(helper.EXIT_OK, self.dispatch("pkg-upgrade", "htop", "vim"))
        self.assertEqual([["apt-mark", "-o", LOCK, "auto", "--", "htop"]], self.marks())
        self.commands.clear()
        self.extended_states.unlink()  # nothing automatic before the run
        self.assertEqual(helper.EXIT_OK, self.dispatch("pkg-reinstall", "vim"))
        self.assertEqual([], self.marks())

    def test_an_apt_mark_failure_changes_nothing(self) -> None:
        self.auto("htop")
        self.on_command = self.apt_clears(mark=(["E: Could not get lock /var/lib/dpkg/lock-frontend"], 100))
        self.assertEqual(helper.EXIT_OK, self.dispatch("pkg-reinstall", "htop"))
        self.assertEqual([["apt-mark", "-o", LOCK, "auto", "--", "htop"]], self.marks())
        self.assertEqual({"event": "done", "id": "htop", "ok": True}, self.done("htop"))
        self.assertEqual({"event": "finished", "ok": True, "failed": []}, self.events()[-1])
        self.assertEqual(1, sum("apt-mark" in line for line in self.logs("packages")))
        self.assertEqual([{"action": "pkg-reinstall", "items": ["htop"], "ok": True}], self.records())

    def test_marks_are_kept_after_a_failed_run_and_in_a_batch(self) -> None:
        self.auto("htop")
        self.query.answers[sim("install", "--only-upgrade", "--no-remove", "--", "htop")] = SIM_OK
        self.on_command = self.apt_clears(code=100)
        self.assertEqual(helper.EXIT_FAILED, self.dispatch("batch", "pkg-upgrade=htop"))
        self.assertEqual([["apt-mark", "-o", LOCK, "auto", "--", "htop"]], self.marks())

    def test_install_keeps_what_apt_marks(self) -> None:
        # pkg-install: the person asked for these packages by name.
        self.auto("htop")
        self.query.answers[sim("install", "--no-remove", "--", "htop")] = SIM_OK
        self.query.answers[("apt-cache", "policy", "--", "htop")] = "htop:\n  Installed: 1\n  Candidate: 2\n"
        self.on_command = self.apt_clears()
        self.assertEqual(helper.EXIT_OK, self.dispatch("pkg-install", "htop"))
        self.assertEqual([], self.marks())

    def test_reading_and_command(self) -> None:
        self.assertEqual(Path("/var/lib/apt/extended_states"), helper_actions.EXTENDED_STATES)
        self.assertEqual(set(), helper_actions.read_auto_marks(self.tmp / "missing"))
        self.auto("htop", "wine32:i386")
        self.assertEqual({"htop", "wine32:i386"}, helper_actions.read_auto_marks(self.extended_states))
        self.assertEqual(["vim", "htop"], helper_actions.lost_auto_marks(["vim", "nginx", "htop"],
                                                                          {"htop", "vim", "nginx"}, {"nginx"}))
        self.assertEqual(["apt-mark", "-o", LOCK, "auto", "--", "htop", "wine32:i386"],
                         helper_actions.apt_mark_auto_command(["htop", "wine32:i386"]))


class FlathubVerbTests(HelperCase):
    def test_update_and_reinstall(self) -> None:
        self.flatpaks = {"org.gnome.Calculator"}
        self.assertEqual(helper.EXIT_OK, self.dispatch("flathub-update", "org.gnome.Calculator"))
        self.assertEqual(helper.EXIT_OK, self.dispatch("flathub-reinstall", "org.gnome.Calculator"))
        self.assertEqual([["/usr/bin/flatpak", "update", "--system", "--noninteractive", "-y", "--",
                           "org.gnome.Calculator"],
                          ["/usr/bin/flatpak", "install", "--system", "--reinstall", "--noninteractive", "-y", "--",
                           "flathub", "org.gnome.Calculator"]], self.commands)
        self.assertEqual({"event": "done", "id": "org.gnome.Calculator", "ok": True}, self.done("org.gnome.Calculator"))
        self.assertEqual(["flathub-update", "flathub-reinstall"], [record["action"] for record in self.records()])

    def test_update_of_an_app_that_is_not_installed_is_refused(self) -> None:
        self.flatpaks = {"org.gnome.Calculator"}
        self.assertEqual(helper.EXIT_FAILED, self.dispatch("flathub-update", "org.gnome.Calculator", "org.gimp.GIMP"))
        self.assertEqual("not-installed", self.done("org.gimp.GIMP")["code"])
        self.assertEqual(1, len(self.commands))

    def test_several_installs_in_one_run(self) -> None:
        installs = []
        with patch.object(helper.flatpak_ops, "install", side_effect=lambda app_id, *_a: installs.append(app_id)):
            self.assertEqual(helper.EXIT_OK, self.dispatch("flathub-install", "a.b.C", "d.e.F"))
        self.assertEqual(["a.b.C", "d.e.F"], installs)
        starts = [(e["id"], e["index"], e["total"]) for e in self.events() if e["event"] == "start"]
        self.assertEqual([("a.b.C", 1, 2), ("d.e.F", 2, 2)], starts)
        self.assertEqual([{"action": "flathub-install", "items": ["a.b.C", "d.e.F"], "ok": True}], self.records())


class RecipeVerbTests(HelperCase):
    def test_recipe_reinstall_runs_install_again(self) -> None:
        self.assertEqual(helper.EXIT_OK, self.dispatch("recipe-reinstall", "zalo-full"))
        self.assertEqual([[str(DATA / "recipes/zalo-full"), "install"]], self.commands)
        self.assertEqual({"event": "start", "id": "zalo-full", "index": 1, "total": 1, "action": "recipe-reinstall"},
                         self.events()[0])
        self.assertEqual({"event": "done", "id": "zalo-full", "ok": True}, self.done("zalo-full"))
        self.assertEqual([{"action": "recipe-reinstall", "items": ["zalo-full"], "ok": True}], self.records())

    def test_a_spec_recipe_runs_through_the_recipe_runner(self) -> None:
        # recipe_kinds: the recipe is recipes/specs/zed.json, which caramos-app-center-recipe runs.
        self.assertEqual(helper.EXIT_OK, self.dispatch("recipe-reinstall", "zed"))
        self.assertEqual([["/usr/lib/caramos-app-center/caramos-app-center-recipe", str(DATA / "recipes/specs/zed.json"),
                           "install"]], self.commands)
        self.assertEqual(("install",), helper_actions.reinstall_steps("zed"))

    def test_a_recipe_that_cannot_install_twice_is_removed_first(self) -> None:
        self.assertEqual(helper.EXIT_OK, self.dispatch("recipe-reinstall", "coccoc"))
        self.assertEqual([[str(DATA / "recipes/coccoc"), "remove"], [str(DATA / "recipes/coccoc"), "install"]],
                         self.commands)
        self.assertEqual(1, sum(event["event"] == "done" for event in self.events()))

    def test_a_failed_removal_stops_there(self) -> None:
        self.on_command = lambda args: (["E: Could not get lock /var/lib/dpkg/lock-frontend"], 100)
        self.assertEqual(helper.EXIT_FAILED, self.dispatch("recipe-reinstall", "coccoc"))
        self.assertEqual([[str(DATA / "recipes/coccoc"), "remove"]], self.commands)
        self.assertFalse(self.done("coccoc")["ok"])

    def test_unknown_and_other_apps_are_refused(self) -> None:
        for app_id in ("nosuchapp", "vlc", "gimp", "firefox"):
            self.assertEqual(helper.EXIT_FAILED, self.dispatch("recipe-reinstall", app_id), app_id)
            self.assertFalse(self.done(app_id)["ok"])
        self.assertEqual([], self.commands)


class ServiceVerbTests(HelperCase):
    def test_service_runs_systemctl(self) -> None:
        self.answer_unit("nginx.service")
        self.assertEqual(helper.EXIT_OK, self.dispatch("service", "stop", "nginx.service"))
        self.assertEqual([["systemctl", "stop", "--", "nginx.service"]], self.commands)
        self.assertEqual({"event": "start", "id": "nginx.service", "index": 1, "total": 1, "action": "service-stop"},
                         self.events()[0])
        self.assertEqual({"event": "done", "id": "nginx.service", "ok": True}, self.done("nginx.service"))

    def test_service_locked_only_start_allowed(self) -> None:
        self.answer_unit("NetworkManager.service")
        self.assertEqual(helper.EXIT_OK, self.dispatch("service", "start", "NetworkManager.service"))
        self.assertEqual([["systemctl", "start", "--", "NetworkManager.service"]], self.commands)
        self.answer_unit("lightdm.service")
        for verb, unit in (("stop", "NetworkManager.service"), ("restart", "NetworkManager.service"),
                           ("disable", "NetworkManager.service"), ("enable", "NetworkManager.service"),
                           ("restart", "lightdm.service")):
            self.commands.clear()
            self.assertEqual(helper.EXIT_FAILED, self.dispatch("service", verb, unit), verb)
            self.assertEqual(("locked", False), (self.done(unit)["code"], self.done(unit)["ok"]), verb)
            self.assertEqual([], self.commands, verb)

    def test_a_dbus_alias_does_not_lock_an_ordinary_service(self) -> None:
        # bluetooth.service is also dbus-org.bluez.service (dbus-*): the lock looks at the unit's own name only.
        self.answer_unit("bluetooth.service", names="bluetooth.service dbus-org.bluez.service")
        for verb in ("stop", "disable"):
            self.commands.clear()
            self.assertEqual(helper.EXIT_OK, self.dispatch("service", verb, "bluetooth.service"), verb)
            self.assertEqual([["systemctl", verb, "--", "bluetooth.service"]], self.commands, verb)
        # Only the Id is asked, never the other names: a regression to any-name would also fail on the answer above.
        self.assertFalse([call for call in self.query.calls if "Names" in call])

    def test_asking_through_an_alias_of_a_locked_unit_stays_locked(self) -> None:
        # The Id of the alias is the locked unit: systemd-networkd.service matches systemd-*.
        self.answer_unit("dbus-org.freedesktop.network1.service", own="systemd-networkd.service")
        self.assertEqual(helper.EXIT_FAILED, self.dispatch("service", "stop", "dbus-org.freedesktop.network1.service"))
        self.assertEqual("locked", self.done("dbus-org.freedesktop.network1.service")["code"])
        self.assertEqual([], self.commands)

    def test_a_name_that_is_itself_listed_stays_locked(self) -> None:
        # display-manager.service is on the list, whatever its Id (lightdm.service) says too.
        self.answer_unit("display-manager.service", own="lightdm.service")
        self.assertEqual(helper.EXIT_FAILED, self.dispatch("service", "stop", "display-manager.service"))
        self.assertEqual("locked", self.done("display-manager.service")["code"])
        self.answer_unit("dm.service", own="lightdm.service")
        self.assertEqual(helper.EXIT_FAILED, self.dispatch("service", "disable", "dm.service"))
        self.assertEqual("locked", self.done("dm.service")["code"])
        self.assertEqual([], self.commands)

    def test_wpa_supplicant_is_locked(self) -> None:
        self.answer_unit("wpa_supplicant.service")
        self.assertEqual(helper.EXIT_FAILED, self.dispatch("service", "stop", "wpa_supplicant.service"))
        self.assertEqual("locked", self.done("wpa_supplicant.service")["code"])
        self.assertEqual([], self.commands)

    def test_a_unit_without_a_usable_id_is_unknown(self) -> None:
        for own in ("", "foo bar", "foo\nbar.service", "../x.service", "x" * 300 + ".service"):
            self.answer_unit("nginx.service", own=own)
            self.assertEqual(helper.EXIT_FAILED, self.dispatch("service", "stop", "nginx.service"), repr(own))
            self.assertEqual("unknown-unit", self.done("nginx.service")["code"], repr(own))
            self.assertEqual([], self.commands, repr(own))

    def test_the_display_manager_is_locked_by_its_own_name(self) -> None:
        # display-manager.service is only an alias of the one in use: gdm, sddm and the rest are listed by name.
        for unit in ("gdm.service", "gdm3.service", "sddm.service", "lxdm.service", "slim.service"):
            self.answer_unit(unit)
            for verb in ("stop", "disable"):
                self.assertEqual(helper.EXIT_FAILED, self.dispatch("service", verb, unit), (unit, verb))
                self.assertEqual("locked", self.done(unit)["code"], (unit, verb))
        self.assertEqual([], self.commands)

    def test_the_network_dispatcher_is_locked(self) -> None:
        self.answer_unit("NetworkManager-dispatcher.service")
        self.assertEqual(helper.EXIT_FAILED, self.dispatch("service", "disable", "NetworkManager-dispatcher.service"))
        self.assertEqual("locked", self.done("NetworkManager-dispatcher.service")["code"])
        self.assertEqual([], self.commands)

    def test_the_id_command_asks_for_the_unit_alone(self) -> None:
        self.assertEqual(["systemctl", "show", "--property=Id", "--value", "--", "a.service"],
                         helper_actions.id_command("a.service"))

    def test_start_refuses_units_people_do_not_start(self) -> None:
        # R50: a static unit has no [Install] section (other units or D-Bus start it): the shutdown and sleep units,
        # rescue, every modprobe@ instance. debug-shell is disabled and locked: it opens a root shell on tty9.
        self.answer_unit("systemd-poweroff.service", file="static")
        self.answer_unit("modprobe@x.service", file="static")
        self.answer_unit("debug-shell.service", file="disabled")
        self.answer_unit("odd.service", file="")
        for unit in ("systemd-poweroff.service", "modprobe@x.service", "debug-shell.service", "odd.service"):
            self.assertEqual(helper.EXIT_FAILED, self.dispatch("service", "start", unit), unit)
            self.assertEqual(("locked", False), (self.done(unit)["code"], self.done(unit)["ok"]), unit)
        self.assertEqual([], self.commands)

    def test_unit_file_states_that_allow_a_verb(self) -> None:
        for file in ("enabled", "enabled-runtime", "indirect"):  # a locked unit meant to run that has stopped
            self.answer_unit("NetworkManager.service", file=file)
            self.commands.clear()
            self.assertEqual(helper.EXIT_OK, self.dispatch("service", "start", "NetworkManager.service"), file)
            self.assertEqual([["systemctl", "start", "--", "NetworkManager.service"]], self.commands)
        for file in ("enabled", "disabled"):
            self.answer_unit("nginx.service", file=file)
            for verb in ("stop", "start", "disable"):
                self.commands.clear()
                self.assertEqual(helper.EXIT_OK, self.dispatch("service", verb, "nginx.service"), (file, verb))
                self.assertEqual([["systemctl", verb, "--", "nginx.service"]], self.commands)
        for file in ("static", "masked", "masked-runtime", "generated", "transient", "bad", "alias", "linked", ""):
            self.answer_unit("nginx.service", file=file)
            self.commands.clear()
            self.assertEqual(helper.EXIT_FAILED, self.dispatch("service", "stop", "nginx.service"), file)
            self.assertEqual("locked", self.done("nginx.service")["code"], file)
            self.assertEqual([], self.commands, file)

    def test_service_unknown_unit_refused(self) -> None:
        self.answer_unit("x.service", state="not-found")
        self.answer_unit("masked.service", state="masked")
        for unit in ("x.service", "masked.service", "unanswered.service"):
            self.assertEqual(helper.EXIT_FAILED, self.dispatch("service", "stop", unit), unit)
            self.assertEqual("unknown-unit", self.done(unit)["code"], unit)
        self.assertEqual([], self.commands)
        self.assertIn(list(load_state("x.service")), self.query.calls)

    def test_service_log_emits_journal_lines(self) -> None:
        self.answer_unit("cups.service")
        lines = ["2026-12-05T10:00:00+07:00 may cupsd[812]: Started", "2026-12-05T10:01:00+07:00 may cupsd[812]: Job 1"]
        self.on_command = lambda args: (lines, 0)
        self.assertEqual(helper.EXIT_OK, self.dispatch("service-log", "cups.service"))
        self.assertEqual([["journalctl", "-u", "cups.service", "-n", "200", "-o", "short-iso", "--no-pager"]],
                         self.commands)
        self.assertEqual(lines, self.logs("cups.service"))
        self.assertEqual({"event": "done", "id": "cups.service", "ok": True}, self.done("cups.service"))
        self.answer_unit("gone.service", state="not-found")
        self.assertEqual(helper.EXIT_FAILED, self.dispatch("service-log", "gone.service"))
        self.assertEqual("unknown-unit", self.done("gone.service")["code"])


class RefreshAndBatchTests(HelperCase):
    def test_apt_refresh(self) -> None:
        self.assertEqual(helper.EXIT_OK, self.dispatch("apt-refresh"))
        self.assertEqual([["apt-get", "-o", LOCK, "update"]], self.commands)
        self.assertEqual({"event": "done", "id": "packages", "ok": True}, self.done("packages"))
        error = "E: The repository 'cdrom://Linux Mint 22.3' does not have a Release file."
        self.on_command = lambda args: ([error], 100)
        self.assertEqual(helper.EXIT_FAILED, self.dispatch("apt-refresh"))
        self.assertEqual("refresh-errors", self.done("packages")["code"])
        self.assertEqual([{"action": "apt-refresh", "items": [], "ok": True},
                          {"action": "apt-refresh", "items": [], "ok": False}], self.records())

    def test_apt_clean(self) -> None:
        self.assertEqual(helper.EXIT_OK, self.dispatch("apt-clean"))
        self.assertEqual([["apt-get", "-o", LOCK, "clean"]], self.commands)
        self.assertEqual({"event": "done", "id": "packages", "ok": True}, self.done("packages"))
        self.on_command = lambda args: (["E: Could not open lock file"], 100)
        self.assertEqual(helper.EXIT_FAILED, self.dispatch("apt-clean"))
        self.assertEqual("clean-errors", self.done("packages")["code"])
        self.assertEqual([{"action": "apt-clean", "items": [], "ok": True},
                          {"action": "apt-clean", "items": [], "ok": False}], self.records())

    def test_flatpak_runtimes_nothing_uses_go(self) -> None:
        platform, gl = "runtime/org.freedesktop.Platform/x86_64/26.08", "runtime/org.freedesktop.Platform.GL.default/x86_64/26.08"
        self.unused = [(platform, 7), (gl, 4)]
        self.assertEqual(helper.EXIT_OK, self.dispatch("flatpak-unused", platform, gl))
        self.assertEqual([["/usr/bin/flatpak", "uninstall", "--system", "--noninteractive", "-y", "--", platform, gl]],
                         self.commands)
        self.assertEqual({"event": "done", "id": "flatpak-runtimes", "ok": True}, self.done("flatpak-runtimes"))
        self.assertEqual([{"action": "flatpak-unused", "items": [platform, gl], "ok": True}], self.records())

    def test_removing_a_flathub_app_removes_the_runtimes_nothing_uses_then(self) -> None:
        # Owner 13/12: removing the last Flathub app left 1.6 GB of runtimes until Cleanup.
        platform, gl = "runtime/org.freedesktop.Platform/x86_64/26.08", "runtime/org.freedesktop.Platform.GL.default/x86_64/26.08"
        self.unused = [(platform, 7), (gl, 4)]
        with patch.object(helper.flatpak_ops, "uninstall") as uninstall:
            self.assertEqual(helper.EXIT_OK, self.dispatch("flathub-remove", "org.gnome.Calculator"))
        uninstall.assert_called_once()
        self.assertEqual([["/usr/bin/flatpak", "uninstall", "--system", "--noninteractive", "-y", "--", platform, gl]],
                         self.commands)
        self.assertEqual({"event": "done", "id": "org.gnome.Calculator", "ok": True}, self.done("org.gnome.Calculator"))

    def test_the_root_check_keeps_what_any_account_uses(self) -> None:
        with patch.object(helper.flatpak_ops, "unused_runtimes", return_value=[]) as unused:
            helper.Helper(CATALOG, DATA / "recipes", io.StringIO()).unused_runtimes()
        unused.assert_called_once_with(every_account=True)

    def test_no_runtime_command_when_every_runtime_is_still_used(self) -> None:
        with patch.object(helper.flatpak_ops, "uninstall"):
            self.assertEqual(helper.EXIT_OK, self.dispatch("flathub-remove", "org.gnome.Calculator"))
        self.assertEqual([], self.commands)

    def test_installing_never_removes_runtimes(self) -> None:
        self.unused = [("runtime/org.gnome.Platform/x86_64/48", 9)]
        with patch.object(helper.flatpak_ops, "install"):
            self.assertEqual(helper.EXIT_OK, self.dispatch("flathub-install", "org.gnome.Calculator"))
        self.assertEqual([], self.commands)

    def test_the_app_is_removed_when_its_runtimes_cannot_go(self) -> None:
        self.unused = [("runtime/org.gnome.Platform/x86_64/48", 9)]
        self.on_command = lambda args: (["error: busy"], 1)
        with patch.object(helper.flatpak_ops, "uninstall"):
            self.assertEqual(helper.EXIT_OK, self.dispatch("flathub-remove", "org.gnome.Calculator"))
        self.assertTrue(self.done("org.gnome.Calculator")["ok"])
        self.assertTrue(any("Cleanup lists them" in line for line in self.logs("org.gnome.Calculator")))

    def test_a_runtime_something_uses_is_not_removed(self) -> None:
        # Checked again as root: only what flatpak itself calls unused goes, and nothing goes if one is not.
        platform, gnome = "runtime/org.freedesktop.Platform/x86_64/26.08", "runtime/org.gnome.Platform/x86_64/48"
        self.unused = [(platform, 7)]
        self.assertEqual(helper.EXIT_FAILED, self.dispatch("flatpak-unused", platform, gnome))
        self.assertEqual([], self.commands)
        self.assertEqual("in-use", self.done("flatpak-runtimes")["code"])

    def test_batch_runs_groups_in_order_with_one_helper_run(self) -> None:
        self.query.answers[sim("install", "--only-upgrade", "--no-remove", "--", "htop")] = SIM_OK
        self.flatpaks = {"x.y.Z"}
        self.assertEqual(helper.EXIT_OK,
                         self.dispatch("batch", "recipe-reinstall=zalo-full", "flathub-update=x.y.Z",
                                       "pkg-upgrade=htop"))
        apt = self.commands.index(helper_actions.apt_command("pkg-upgrade", ["htop"]))
        flatpak = next(i for i, command in enumerate(self.commands) if command[0] == "/usr/bin/flatpak")
        recipe = self.commands.index([str(DATA / "recipes/zalo-full"), "install"])
        self.assertLess(apt, flatpak)
        self.assertLess(flatpak, recipe)
        finished = [event for event in self.events() if event["event"] == "finished"]
        self.assertEqual([{"event": "finished", "ok": True, "failed": []}], finished)
        self.assertEqual("finished", self.events()[-1]["event"])
        # One history record per group, each as the verb alone writes it.
        self.assertEqual([{"action": "pkg-upgrade", "items": ["htop"], "ok": True},
                          {"action": "flathub-update", "items": ["x.y.Z"], "ok": True},
                          {"action": "recipe-reinstall", "items": ["zalo-full"], "ok": True}], self.records())

    def test_batch_reports_unknown_catalog_ids_when_it_runs(self) -> None:
        self.assertEqual(helper.EXIT_FAILED, self.dispatch("batch", "install=nosuchapp", "recipe-reinstall=nosuchapp"))
        self.assertEqual(2, sum(event["event"] == "done" and event.get("error") == "unknown app"
                                for event in self.events()))
        self.assertEqual({"event": "finished", "ok": False, "failed": ["nosuchapp", "nosuchapp"]}, self.events()[-1])
        self.assertEqual([{"action": "install", "items": ["nosuchapp"], "ok": False},
                          {"action": "recipe-reinstall", "items": ["nosuchapp"], "ok": False}], self.records())
        self.assertEqual([], self.commands)

    def test_run_methods_check_their_arguments_too(self) -> None:
        run = self.make_helper()
        for call in (lambda: run.run_packages("pkg-purge", ["htop"]), lambda: run.run_packages("pkg-remove", ["-rf"]),
                     lambda: run.run_flathub_many("flathub-update", ["not_an_id"]),
                     lambda: run.run_recipe_reinstall("../zoom"), lambda: run.run_service("poke", "x.service"),
                     lambda: run.run_service("stop", "../x.service"), lambda: run.run_service_log("x.socket"),
                     lambda: run.run_batch([("pkg-remove", "htop")]), lambda: run.run_batch([("install", "../x")])):
            with self.assertRaises(helper.UsageError):
                call()
        self.assertEqual([], self.commands)
        self.assertEqual("", self.stream.getvalue())


class HistoryTests(HelperCase):
    def test_history_record_written(self) -> None:
        self.answer_unit("cups.service")
        self.assertEqual(helper.EXIT_OK, self.dispatch("service", "start", "cups.service"))
        (record,) = history.read_records(self.history_file)
        self.assertEqual({"action": "service-start", "items": ["cups.service"], "ok": True},
                         {key: value for key, value in record.items() if key != "time"})
        self.assertIsNotNone(datetime.fromisoformat(record["time"]).tzinfo)

    def test_old_verbs_are_recorded_after_they_run(self) -> None:
        with patch.object(helper.Helper, "run", return_value=helper.EXIT_FAILED) as run, \
                patch.object(helper.Helper, "run_flathub", return_value=helper.EXIT_OK) as run_flathub:
            self.assertEqual(helper.EXIT_FAILED, self.dispatch("install", "vlc", "zoom"))
            self.assertEqual(helper.EXIT_OK, self.dispatch("flathub-remove", "org.gnome.Calculator"))
        run.assert_called_once_with("install", ["vlc", "zoom"])
        run_flathub.assert_called_once_with("flathub-remove", "org.gnome.Calculator")
        self.assertEqual([{"action": "install", "items": ["vlc", "zoom"], "ok": False},
                          {"action": "flathub-remove", "items": ["org.gnome.Calculator"], "ok": True}], self.records())

    def test_a_record_that_cannot_be_written_changes_nothing(self) -> None:
        blocker = self.tmp / "not-a-directory"
        blocker.write_text("", encoding="utf-8")
        self.history_file = blocker / "history.jsonl"
        self.answer_unit("cups.service")
        self.assertEqual(helper.EXIT_OK, self.dispatch("service", "start", "cups.service"))
        self.assertEqual({"event": "done", "id": "cups.service", "ok": True}, self.done("cups.service"))
        self.assertEqual({"event": "finished", "ok": True, "failed": []}, self.events()[-1])
        self.assertEqual(1, sum("Could not write" in line for line in self.logs("cups.service")))


class FakeHelperTests(unittest.TestCase):
    def run_fake(self, *argv: str) -> list[dict]:
        out = io.StringIO()
        with patch.dict(os.environ, {"CARAMOS_APP_CENTER_FAKE_DELAY": "0", "CARAMOS_APP_CENTER_FAKE_FAIL": ""}), \
                contextlib.redirect_stdout(out):
            fake_helper.main(list(argv))
        return [json.loads(line) for line in out.getvalue().splitlines()]

    def test_fake_helper_accepts_new_verbs(self) -> None:
        events = self.run_fake("pkg-upgrade", "a", "b")
        self.assertEqual(["a", "b"], [event["id"] for event in events if event["event"] == "done"])
        self.assertEqual("packages", events[0]["id"])
        for argv in (["service", "stop", "nginx.service"], ["service-log", "cups.service"], ["apt-refresh"], ["apt-clean"],
                     ["recipe-reinstall", "zalo-full"], ["flathub-update", "a.b.C", "d.e.F"],
                     ["batch", "install=gimp", "pkg-install=htop", "pkg-upgrade=vim"]):
            events = self.run_fake(*argv)
            self.assertEqual(1, sum(event["event"] == "finished" for event in events), argv)
            self.assertEqual("finished", events[-1]["event"], argv)
        self.assertTrue(any(event["event"] == "log" for event in self.run_fake("service-log", "cups.service")))
        batch = self.run_fake("batch", "pkg-upgrade=vim", "install=gimp")
        self.assertEqual(["gimp", "vim"], [event["id"] for event in batch if event["event"] == "done"])


class PolicyTests(unittest.TestCase):
    def test_policy_message_mentions_services(self) -> None:
        action = ET.parse(POLICY).getroot().find("action")
        messages = {message.get(XML_LANG, ""): message.text for message in action.findall("message")}
        self.assertEqual("Authentication is required to install, remove or update apps, or to control services",
                         messages[""])
        self.assertEqual("Cần mật khẩu để cài, gỡ, cập nhật ứng dụng hoặc điều khiển dịch vụ", messages["vi"])


if __name__ == "__main__":
    unittest.main()
