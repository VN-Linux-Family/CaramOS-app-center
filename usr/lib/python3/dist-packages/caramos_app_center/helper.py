"""Privileged App Center helper, started through pkexec.

    caramos-app-center-helper install <app-id>...
    caramos-app-center-helper remove <app-id>
    caramos-app-center-helper flathub-install <flathub-app-id>
    caramos-app-center-helper flathub-remove <flathub-app-id>
    caramos-app-center-helper deb-install|appimage-install|appimage-remove ...   (helper_actions.py, local_install.py)

The flathub- actions are for an app the catalog does not have, opened from an install link of the VNLF app site
(links.py): one app id that passes Flatpak's id rules, installed for the system from the Flathub remote only.

It reads the root-owned catalog from its fixed path (never from the environment or arguments),
installs each app with the method the catalog names and writes progress as JSON lines on stdout.

The verbs for packages, several Flathub apps, recipes, services and the apt lists, and batch, are read and checked in
helper_actions.py; Helper runs them here. Every command adds one line to history.HISTORY_FILE.
"""

from __future__ import annotations

import contextlib
import fcntl
import os
import re
import subprocess
import sys
import threading
import time
from collections.abc import Callable, Sequence
from datetime import datetime
from pathlib import Path

from . import (cleanup, detect, flatpak_ops, helper_actions, history, local_files, local_install, package_scripts, pkgdb, protected,
               system_updates, webapp)
from .catalog import CATALOG_FILE, ID_RE, RECIPE_DIR, SPEC_SUBDIR, App, Catalog, CatalogError, flathub_app, load_catalog
from .events import emit
from .links import is_flathub_id

LOCK_FILE = Path("/run/caramos-app-center.lock")
# Runs the recipes that are specs (recipe_kinds).
RECIPE_RUNNER = Path("/usr/lib/caramos-app-center/caramos-app-center-recipe")
MAX_APPS = 40
# A run that hangs ends. A download that stands still ends by itself (recipes/lib/common.sh), so this is only for what
# never ends: 500 MB at 50 KB a second take 2 hours 50 minutes, and LINE's Wine is larger.
RECIPE_TIMEOUT = 8 * 3600
RECIPE_ENV = {"PATH": "/usr/sbin:/usr/bin:/sbin:/bin", "LANG": "C.UTF-8", "HOME": "/root", "DEBIAN_FRONTEND": "noninteractive"}
# apt-get and apt-mark wait up to 10 minutes for another program's apt or dpkg run (Update Manager, the OTA).
APT_LOCK_WAIT = ("-o", "DPkg::Lock::Timeout=600")
# pkg-remove waits for the lock itself, before its last simulation (Helper._wait_for_dpkg_lock), and then removes at
# once: a program that took the lock in between fails the run, which removes nothing (spec 7.7 step 4).
APT_NO_LOCK_WAIT = ("-o", "DPkg::Lock::Timeout=0")
# The orphans that were there before stay (spec 7.7), whatever apt.conf says; protected.APT_SIM simulates the same.
APT_KEEP_ORPHANS = ("-o", "APT::Get::AutomaticRemove=false")
# dpkg asks nothing about configuration files, as in the recipes (recipes/lib/common.sh): nobody can answer it here,
# and at its question it read end-of-file and failed (CaramOS ticket H-1207). A configuration file someone changed
# stays as it is; any other takes the package's version.
_APT_OPTIONS = ("-o", "APT::Status-Fd=1", "-o", "Dpkg::Options::=--force-confdef", "-o",
                "Dpkg::Options::=--force-confold", "-y")
APT_BASE = ["apt-get", *APT_LOCK_WAIT, *_APT_OPTIONS]
APT_REMOVE_BASE = ["apt-get", *APT_NO_LOCK_WAIT, *APT_KEEP_ORPHANS, *_APT_OPTIONS]
# The lock apt and dpkg hold for a whole run (an fcntl lock, which flock does not see), and how pkg-remove waits for
# it: as long as APT_LOCK_WAIT, with apt's own words, so the window says it is waiting (ui/jobs.LOCK_LINES).
DPKG_FRONTEND_LOCK = Path("/var/lib/dpkg/lock-frontend")
DPKG_LOCK_WAIT = 600
DPKG_LOCK_POLL = 1
DPKG_LOCK_WAITING = f"Waiting for cache lock: Could not get lock {DPKG_FRONTEND_LOCK}. It is held by another program."
# CaramOS' background system updates (system_updates.py, caramos-ota 1.5.4.9) install the waiting Ubuntu updates once a
# day; the App Center's apt runs wait for that run instead of installing the same packages beside it (ui/jobs.py
# words the wait).
SYSTEM_UPDATES_WAITING = "Waiting for CaramOS' background system updates (caramos-ota-system-update.service) to finish"
SYSTEM_UPDATES_WAIT = 1800
SYSTEM_UPDATES_POLL = 5
APT_UPDATE = ["apt-get", *APT_LOCK_WAIT, "update"]
APT_CLEAN = ["apt-get", *APT_LOCK_WAIT, "clean"]
PROGRESS_RE = re.compile(r"^PROGRESS\s+(\d{1,3})\s*$")
REASON_MAX = 300
# debconf's database, which a running installer keeps locked (ubiquity on the live USB, Update Manager): a
# package that asks a debconf question cannot be installed meanwhile ("config.dat is locked", ticket H-1091).
DEBCONF_DB = Path("/var/cache/debconf/config.dat")
DEBCONF_LOCKED = "config.dat is locked by another process"
DEBCONF_WAIT = 900
DEBCONF_POLL = 3
# The line dpkg prints before the packages it could not configure.
DPKG_ERRORS = "Errors were encountered while processing:"
# dpkg's journal: files named by number are left there when dpkg stopped half-way (the computer was turned off while
# it installed). APT then refuses every install, "dpkg was interrupted, you must manually run 'dpkg --configure -a'"
# (CaramOS tickets H-1218, H-1221); the helper runs it first. APT looks at the same files.
DPKG_UPDATES = Path("/var/lib/dpkg/updates")
DPKG_CONFIGURE = ["dpkg", "--configure", "-a", "--force-confdef", "--force-confold"]
# An install that stopped after dpkg unpacked its packages but before it installed them all leaves packages without
# what they depend on: the live USB dropped off while the Microsoft fonts installed, ubuntu-release-upgrader-core
# never came, and APT refused every install after it, "Unmet dependencies. Try 'apt --fix-broken install'" (CaramOS
# ticket H-1263); dpkg --configure -a cannot finish that. apt-get check finds it, and the helper runs apt-get -f install
# first, unless its simulation removes a package: removing something is for a person to decide. --no-remove keeps it so
# when another program changed the packages between the simulation and the run.
APT_CHECK = ["apt-get", "-o", "Debug::NoLocking=1", "check"]
APT_UNMET = "Unmet dependencies"
APT_FIX_SIM = ["apt-get", "-s", "-o", "Debug::NoLocking=1", *APT_KEEP_ORPHANS, "-f", "install"]
APT_FIX = [*APT_BASE, *APT_KEEP_ORPHANS, "--no-remove", "-f", "install"]
APT_CHECK_TIMEOUT = 120
FLATHUB_ACTIONS = {"flathub-install": "install", "flathub-remove": "remove"}
# The id of the events of an installer file's run (deb-install, appimage-install, appimage-remove): the window's
# stand-in app for the file has it too (ui/filepage.py).
FILE_JOB = "file"
# What apt-get says when its package lists are older than the archive (recipe_kinds.system.STALE_LISTS).
STALE_LISTS = ("Failed to fetch", "Unable to fetch some archives", "Unable to locate package",
               "has no installation candidate", "Hash Sum mismatch", "File has unexpected size")
# What a computer without Flatpak gets before a Flatpak app (both come with CaramOS; only someone forcing them out
# removes them).
FLATPAK_PACKAGES = ("flatpak", "gir1.2-flatpak-1.0")

EXIT_OK = 0
EXIT_FAILED = 1
EXIT_USAGE = 2


class UsageError(ValueError):
    pass


class AptFailed(RuntimeError):
    """An apt-get run of the package verbs that exited with an error."""


class InstallError(RuntimeError):
    """A failure the App Center explains in the user's language (code), with the packages it is about. system: packages
    of the system itself (not apps of the catalog) that it is about too."""

    def __init__(self, message: str, code: str = "", packages: tuple[str, ...] = (),
                 system: tuple[str, ...] = ()) -> None:
        super().__init__(message)
        self.code = code
        self.packages = packages
        self.system = system


def debconf_locked(path: Path = DEBCONF_DB) -> bool:
    try:
        with path.open("rb") as handle:
            try:
                fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                return True
            fcntl.flock(handle, fcntl.LOCK_UN)
    except OSError:
        return False
    return False


def dpkg_locked(path: Path = DPKG_FRONTEND_LOCK) -> bool:
    """Whether another program holds the dpkg frontend lock. apt and dpkg take it with fcntl (POSIX) locks, so this asks
    with one too, and lets it go at once. A lock file that cannot be opened counts as free: the removal then runs
    without waiting for the lock (APT_NO_LOCK_WAIT), and fails if it is taken."""

    try:
        descriptor = os.open(path, os.O_RDWR | os.O_CLOEXEC)
    except OSError:
        return False
    try:
        try:
            fcntl.lockf(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:   # EAGAIN or EACCES: another process holds it (or it cannot be asked: waited for too)
            return True
        fcntl.lockf(descriptor, fcntl.LOCK_UN)
        return False
    finally:
        os.close(descriptor)


class DpkgErrors:
    """Reads the packages dpkg could not configure, and whether debconf's database was locked, out of apt-get or
    recipe output."""

    def __init__(self) -> None:
        self.packages: list[str] = []
        self.debconf_locked = False
        self._listing = False
        self._disk_full = False
        self._network_lines = 0   # how many more lines a lost connection explains a failure

    def watch(self, line: str) -> None:
        """Every line of the job's output: a full disk, and a lost connection when it is among the last lines (a
        download tried again may well have worked)."""

        trouble = trouble_of(line)
        self._disk_full = self._disk_full or trouble == "disk-full"
        self._network_lines = NETWORK_LINES if trouble == "network" else max(0, self._network_lines - 1)

    @property
    def trouble(self) -> str:
        """"disk-full", "network" or ""."""

        return "disk-full" if self._disk_full else "network" if self._network_lines else ""

    def feed(self, line: str) -> None:
        if DEBCONF_LOCKED in line:
            self.debconf_locked = True
        if line.strip() == DPKG_ERRORS:
            self._listing = True
        elif self._listing and line.startswith(" ") and line.strip():
            name = line.strip()
            if name not in self.packages:
                self.packages.append(name)
        else:
            self._listing = False


def parse_args(argv: list[str]) -> tuple[str, list[str]]:
    if len(argv) == 2 and argv[0] in FLATHUB_ACTIONS:
        if not is_flathub_id(argv[1]):
            raise UsageError(f"invalid Flathub app id: {argv[1]!r}")
        return argv[0], [argv[1]]
    if len(argv) < 2 or argv[0] not in ("install", "remove"):
        raise UsageError("usage: caramos-app-center-helper install|remove <app-id>... | "
                         "flathub-install|flathub-remove <flathub-app-id>")
    action, ids = argv[0], argv[1:]
    if len(ids) > MAX_APPS or (action == "remove" and len(ids) != 1):
        raise UsageError("too many app ids")
    for app_id in ids:
        if not ID_RE.fullmatch(app_id):
            raise UsageError(f"invalid app id: {app_id!r}")
    if len(set(ids)) != len(ids):
        raise UsageError("duplicate app ids")
    return action, ids


def apt_progress(line: str) -> int | None:
    """Map APT::Status-Fd lines (dlstatus:/pmstatus:) to 0-100, downloads first."""

    parts = line.split(":", 3)
    if len(parts) < 3 or parts[0] not in ("dlstatus", "pmstatus"):
        return None
    try:
        percent = float(parts[2])
    except ValueError:
        return None
    return int(percent / 2) if parts[0] == "dlstatus" else int(50 + percent / 2)


def _stream(args: list[str], on_line: Callable[[str], None], *, env: dict[str, str] | None = None,
            timeout: int = RECIPE_TIMEOUT) -> int:
    process = subprocess.Popen(args, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, env=env,
                               stdin=subprocess.DEVNULL)
    timer = threading.Timer(timeout, process.kill)
    timer.start()
    try:
        assert process.stdout is not None
        for raw in process.stdout:
            on_line(raw.rstrip("\n"))
        return process.wait()
    finally:
        timer.cancel()


# What apt-get, curl and flatpak print when the disk is full or the network is away. Of the network only lines that end a
# download: apt-get update also warns (W:) about a source that is gone while the install itself goes on.
DISK_FULL = re.compile(r"No space left on device|You don't have enough free space|not enough (?:free |disk )?space", re.I)
NETWORK_LINES = 25
NETWORK_AWAY = re.compile(r"(?:^E:|^curl: \(|^error:|<urlopen error).*(?:Network is unreachable|Could not resolve|Couldn't resolve|"
                          r"Temporary failure resolving|Could not connect|Couldn't connect|Failed to connect|"
                          r"Connection timed out|No route to host|Operation too slow|Operation timed out|"
                          r"Recv failure|Connection reset)", re.I)


def trouble_of(line: str) -> str:
    """"disk-full" or "network" when a line of a job's output says so, else ""."""

    if DISK_FULL.search(line):
        return "disk-full"
    return "network" if NETWORK_AWAY.search(line) else ""


def removed_along(packages: tuple[str, ...] | list[str], run: Callable[[list[str]], str] = detect._run) -> list[str]:
    """The packages someone installed on purpose that apt-get would remove together with these, because they need
    them: what removing an app must not take away without asking (Ký số đa năng and VGCA_XeOnline needed the packages
    of the "Hỗ trợ USB token" entry up to App Center 0.4). Packages apt installed only as dependencies may go, as
    before. Empty when apt-get cannot say."""

    removed = set()
    for line in run(["apt-get", "-s", "-o", "Debug::NoLocking=1", "remove", "--", *packages]).splitlines():
        if line.startswith("Remv "):
            removed.add(line.split()[1].split(":")[0])
    others = removed - set(packages)
    if not others:
        return []
    automatic = set(run(["apt-mark", "showauto"]).split())
    return sorted(name for name in others if name not in automatic)


def _run_status(args: list[str]) -> tuple[int, str]:
    """The exit status and the output (stdout and stderr) of a command run with the recipes' environment; -1 when it
    could not run."""

    try:
        completed = subprocess.run(args, check=False, capture_output=True, text=True, env=dict(RECIPE_ENV),
                                   stdin=subprocess.DEVNULL, timeout=APT_CHECK_TIMEOUT)
    except (OSError, subprocess.TimeoutExpired):
        return -1, ""
    return completed.returncode, completed.stdout + completed.stderr


def dependencies_broken(run: Callable[[list[str]], tuple[int, str]] = _run_status) -> bool:
    """Whether apt-get check finds packages without what they depend on (APT_CHECK). Any other failure of apt-get
    check (a lock it could not open, a list it could not read) is not that."""

    code, output = run(APT_CHECK)
    return code != 0 and APT_UNMET in output


def fix_removals(run: Callable[[list[str]], tuple[int, str]] = _run_status) -> list[str] | None:
    """The packages apt-get -f install would remove, from its simulation (APT_FIX_SIM); None when it cannot say."""

    code, output = run(APT_FIX_SIM)
    if code != 0:
        return None
    return sorted({line.split()[1].split(":")[0] for line in output.splitlines() if line.startswith("Remv ")})


def dpkg_interrupted(updates: Path = DPKG_UPDATES) -> bool:
    try:
        return any(entry.name.isdigit() for entry in updates.iterdir())
    except OSError:
        return False


class Helper:
    def __init__(self, catalog: Catalog, recipe_dir: Path = RECIPE_DIR, stream=None) -> None:
        self.catalog = catalog
        self.recipe_dir = recipe_dir
        self.recipe_runner = RECIPE_RUNNER
        self.stream = stream
        self.apt_updated = False
        self.dpkg_errors = DpkgErrors()
        self.debconf_locked = debconf_locked
        self.debconf_wait = DEBCONF_WAIT
        self.dpkg_locked = dpkg_locked
        self.dpkg_lock_wait = DPKG_LOCK_WAIT
        self.system_updates_running = system_updates.running
        self.system_updates_wait = SYSTEM_UPDATES_WAIT
        self.installed_apps = detect.installed_apps
        self.installed_debs = detect.installed_debs
        self.launcher_dir = webapp.LAUNCHER_DIR
        self.flathub_state = flatpak_ops.flathub_state
        self.dpkg_interrupted = dpkg_interrupted
        self.dpkg_finished = False
        self.dependencies_broken = dependencies_broken
        self.fix_removals = fix_removals
        self.dependencies_checked = False
        self.removed_along = removed_along
        self.repair_scripts = package_scripts.repair
        self.scripts_repaired = False
        # The verbs of helper_actions read the computer themselves, as root: the package database, protected.json from
        # its fixed path, the running kernel, the system's Flatpak apps. Their commands run through query, with the
        # recipes' fixed environment.
        self.query = helper_actions.query
        self.read_packages = lambda: pkgdb.read_packages(self.query)
        self.load_protected = protected.load_protected
        self.kernel_release = lambda: os.uname().release
        self.system_language = helper_actions.system_language
        self.flatpak_apps = lambda: helper_actions.installed_flatpaks(self.query)
        self.unused_runtimes = lambda: flatpak_ops.unused_runtimes(every_account=True)
        self.history_file = history.HISTORY_FILE
        self.extended_states = helper_actions.EXTENDED_STATES

    def emit(self, event: str, **fields) -> None:
        emit(event, self.stream, **fields)

    def _progress(self, app: App, percent: int, message: str = "") -> None:
        self.emit("progress", id=app.id, percent=max(0, min(100, percent)), message=message)

    def _log(self, app: App, line: str) -> None:
        if line.strip():
            self.dpkg_errors.watch(line)
            self.emit("log", id=app.id, line=line)

    def recipe_command(self, app: App, action: str) -> list[str]:
        """A recipe script runs itself; a spec (recipes/specs/<recipe>.json) runs through RECIPE_RUNNER."""

        spec = self.recipe_dir / SPEC_SUBDIR / f"{app.recipe}.json"
        if spec.is_file():
            return [str(self.recipe_runner), str(spec), action]
        recipe = self.recipe_dir / app.recipe
        if not (recipe.is_file() and os.access(recipe, os.X_OK)):
            raise RuntimeError(f"recipe {app.recipe} is missing")
        return [str(recipe), action]

    def _recipe(self, app: App, action: str) -> None:
        command = self.recipe_command(app, action)
        # A recipe runs apt-get itself, which waits 10 minutes for the dpkg lock: less than a background run takes.
        self._wait_for_system_updates(app)

        last_line = ""

        def on_line(line: str) -> None:
            nonlocal last_line
            match = PROGRESS_RE.match(line)
            if match:
                self._progress(app, int(match.group(1)))
            else:
                self._log(app, line)
                self.dpkg_errors.feed(line)
                last_line = line.strip() or last_line

        code = _stream(command, on_line, env=dict(RECIPE_ENV))
        if code != 0:
            # What a recipe printed last says why it stopped (its own message, curl or apt-get).
            raise RuntimeError(last_line[:REASON_MAX] or f"{app.recipe} {action} exited with {code}")

    def _apt(self, app: App, action: str) -> None:
        before = self._automatic_leftovers() if action == "remove" else None
        self._apt_packages(app, action, app.apt_packages)
        if before is not None:
            self._remove_what_came_along(app, before)
        self._progress(app, 100)

    def _apt_line(self, app: App, line: str) -> bool:
        """One line of an apt-get run with APT::Status-Fd=1: a status line is the app's progress, any other line its
        log, which dpkg_errors reads too. True for the other lines."""

        percent = apt_progress(line)
        if percent is not None:
            self._progress(app, percent)
            return False
        if line.startswith(("dlstatus:", "pmstatus:", "media-change:")):
            return False
        self._log(app, line)
        self.dpkg_errors.feed(line)
        return True

    def _update_lists_once(self, app: App) -> None:
        """apt-get update before the first apt-get run that downloads; first, CaramOS' background system updates finish
        (_wait_for_system_updates)."""

        self._wait_for_system_updates(app)
        if self.apt_updated:
            return
        self._log(app, "apt-get update")
        # A source that no longer works (another program's repository, the CD-ROM line the installer adds
        # on the live USB) fails apt-get update as a whole, though the other lists are fresh.
        if _stream(list(APT_UPDATE), lambda line: self._log(app, line), env=dict(RECIPE_ENV)) != 0:
            self._log(app, "apt-get update reported errors; installing from the lists it has")
        self.apt_updated = True

    def _apt_packages(self, app: App, action: str, packages: tuple[str, ...]) -> None:
        env = dict(RECIPE_ENV)

        def on_line(line: str) -> None:
            self._apt_line(app, line)

        if action == "install":
            self._update_lists_once(app)
        verb = "install" if action == "install" else "remove"
        if action == "remove":
            apps, system = self._needed_by(self.removed_along(packages))
            if apps or system:
                raise InstallError(f"other software on this computer needs it: {', '.join(apps + system)}",
                                   code="needed-by", packages=tuple(apps), system=tuple(system))
        # "recommends": false in the catalog: only what the packages need (catalog.App.recommends).
        without = ["--no-install-recommends"] if action == "install" and not app.recommends else []
        if _stream([*APT_BASE, verb, *without, "--", *packages], on_line, env=env) != 0:
            raise RuntimeError(f"apt-get {verb} failed")

    def _automatic_leftovers(self) -> set[str] | None:
        """What apt-get autoremove would remove now; None when it cannot say."""

        output = self.query([*protected.APT_SIM, "autoremove"])
        if not output.strip() or any(line.startswith("E:") for line in output.splitlines()):
            return None
        return set(cleanup.parse_autoremove(output))

    def _remove_what_came_along(self, app: App, before: set[str]) -> None:
        """After an app of Ubuntu's archive went: the packages apt installed only for it (VLC left 15 of them, GCompris
        its big data package). Only what nothing needs since this removal: what was left over before stays for the
        Cleanup page. Never a locked package (protected.json), and nothing that takes others along: then all of them stay
        for Cleanup, which shows them first. The app is removed either way."""

        left = sorted((self._automatic_leftovers() or set()) - before)
        if not left:
            return
        try:
            packages, locks = self.read_packages(), self.load_protected()
            code = protected.check_helper_removal(left, packages, locks,
                                                  protected.lock_context(packages, locks, self.kernel_release()), self.query)
        except (protected.ProtectedError, OSError) as exc:
            code = str(exc)
        if code:
            self._log(app, f"What came with it stays for Cleanup ({code}): " + ", ".join(left))
            return
        self._log(app, "Removing packages that came with it and nothing uses any more: " + ", ".join(left))
        if _stream([*APT_BASE, "remove", "--", *left], lambda line: self._apt_line(app, line), env=dict(RECIPE_ENV)) != 0:
            self._log(app, "apt-get could not remove them; Cleanup lists them")

    def _needed_by(self, packages: list[str]) -> tuple[list[str], list[str]]:
        """These packages as the catalog's apps that need them (Ký số đa năng for ky-so-da-nang), and the rest by
        package name: parts of the system, such as a Linux Mint metapackage, that the user is not asked to remove."""

        apps: list[str] = []
        system: list[str] = []
        for package in packages:
            app = next((app for app in self.catalog.apps.values()
                        if package == (app.detect or {}).get("deb") or package in app.apt_packages), None)
            if app is None:
                system.append(package)
            elif app.name not in apps:
                apps.append(app.name)
        return apps, system

    def _web(self, app: App, action: str) -> None:
        """A website in its own window: its launcher, written from the catalog; the window's WebKit bindings come with
        CaramOS and are installed here only when someone removed them."""

        if action == "install":
            installed = self.installed_debs(webapp.RUNTIME_PACKAGES)
            missing = tuple(package for package in webapp.RUNTIME_PACKAGES if package not in installed)
            if missing:
                self._apt_packages(app, "install", missing)
            path = webapp.write_launcher(app, self.launcher_dir)
            self._log(app, f"Wrote {path}")
        elif not webapp.remove_launcher(app, self.launcher_dir):
            raise RuntimeError(f"{webapp.launcher_path(app.id, self.launcher_dir)} was not written by the App Center")
        self._progress(app, 100)

    def _ensure_flathub(self, app: App) -> None:
        """Flatpak and the system's Flathub remote, before installing a Flatpak app: installed, added or turned back on
        when someone removed them (the App Center told the user it would)."""

        state = self.flathub_state()
        if state == flatpak_ops.NO_FLATPAK:
            self._log(app, "Flatpak is not installed: installing it first")
            self._apt_packages(app, "install", FLATPAK_PACKAGES)
            state = self.flathub_state()
            if state == flatpak_ops.NO_FLATPAK:
                raise RuntimeError("Flatpak could not be installed")
        for command in flatpak_ops.flathub_setup_commands(state):
            self._log(app, "Turning on Flathub: " + " ".join(command[1:]))
            if _stream(command, lambda line: self._log(app, line), env=dict(RECIPE_ENV)) != 0:
                raise RuntimeError("Flathub could not be turned on")

    def _flatpak(self, app: App, action: str) -> None:
        if action == "install":
            self._ensure_flathub(app)
        operation = flatpak_ops.install if action == "install" else flatpak_ops.uninstall
        operation(app.flatpak_id, lambda percent, message: self._progress(app, percent, message), lambda line: self._log(app, line))
        if action == "remove":
            self._remove_unused_runtimes(app)

    def _remove_unused_runtimes(self, app: App) -> None:
        """After a Flathub app went: the runtimes nothing uses any more (often 1-2 GB once the last app is gone), with
        the check of the Cleanup page (flatpak_ops.unused_runtimes, every account's own Flatpak apps kept). The app is
        removed either way: a runtime that cannot go is only logged, and Cleanup still lists it."""

        try:
            refs = [ref for ref, _size in self.unused_runtimes()]
        except Exception as exc:  # noqa: BLE001 - the removal of the app stands
            self._log(app, f"Could not check for Flatpak runtimes nothing uses: {exc}")
            return
        if not refs:
            return
        self._log(app, "Removing Flatpak runtimes nothing uses any more: " + ", ".join(refs))
        command = [str(flatpak_ops.FLATPAK), "uninstall", "--system", "--noninteractive", "-y", "--", *refs]
        if _stream(command, lambda line: self._log(app, line), env=dict(RECIPE_ENV)) != 0:
            self._log(app, "flatpak could not remove the runtimes; Cleanup lists them")

    def _wait_for_debconf(self, app: App) -> None:
        if not self.debconf_locked():
            return
        self._log(app, "Waiting for another program to finish installing software (debconf is locked)")
        deadline = time.monotonic() + self.debconf_wait
        while self.debconf_locked():
            if time.monotonic() > deadline:
                raise InstallError("another program is installing software and keeps debconf locked", code="busy")
            time.sleep(DEBCONF_POLL)

    def _wait_for_system_updates(self, job: App) -> None:
        """While caramos-ota's background run installs system updates, at most system_updates_wait seconds; then
        "busy". The run holds the dpkg lock only while it installs, so the lock alone would let the App Center's
        apt-get update and install slip in between its steps."""

        if not self.system_updates_running():
            return
        self._log(job, SYSTEM_UPDATES_WAITING)
        deadline = time.monotonic() + self.system_updates_wait
        while self.system_updates_running():
            if time.monotonic() > deadline:
                raise InstallError("CaramOS is installing system updates in the background", code="busy")
            time.sleep(SYSTEM_UPDATES_POLL)

    def _wait_for_dpkg_lock(self, job: App) -> None:
        """Until no other program holds the dpkg lock, at most dpkg_lock_wait seconds; then "busy". CaramOS'
        background system updates first: a run of 150 packages holds the lock longer than that."""

        self._wait_for_system_updates(job)
        if not self.dpkg_locked():
            return
        self._log(job, DPKG_LOCK_WAITING)
        deadline = time.monotonic() + self.dpkg_lock_wait
        while self.dpkg_locked():
            if time.monotonic() > deadline:
                raise InstallError("another program is installing software and keeps the dpkg lock", code="busy")
            time.sleep(DPKG_LOCK_POLL)

    def _repair_package_scripts(self, app: App) -> None:
        """Once, the scripts of outside packages that stop apt-get (package_scripts.py): with WPS half-configured,
        every install and removal failed."""

        if self.scripts_repaired:
            return
        self.scripts_repaired = True
        try:
            package_scripts.report(self.repair_scripts(), log=lambda line: self._log(app, line))
        except OSError as exc:
            self._log(app, f"Could not repair package scripts: {exc}")

    def _finish_interrupted_dpkg(self, app: App) -> None:
        """dpkg --configure -a, once, when an earlier install stopped half-way: without it every install fails."""

        if self.dpkg_finished or not self.dpkg_interrupted():
            return
        self.dpkg_finished = True
        self._log(app, "An earlier install was interrupted (the computer was turned off while it installed): "
                       "finishing it first with dpkg --configure -a")
        if _stream(DPKG_CONFIGURE, lambda line: self._log(app, line), env=dict(RECIPE_ENV)) != 0:
            self._log(app, "dpkg could not finish the interrupted install; the install may fail")

    def _fix_broken_dependencies(self, app: App) -> None:
        """apt-get -f install, once, when an earlier install left packages without what they depend on (APT_CHECK):
        without it every install fails. Not when it would remove a package; the install then fails as before."""

        if self.dependencies_checked:
            return
        self.dependencies_checked = True
        if not self.dependencies_broken():
            return
        removals = self.fix_removals()
        if removals is None:
            self._log(app, "Packages lack what they depend on, and apt-get could not say how to fix it; "
                           "the install may fail")
            return
        if removals:
            self._log(app, "Packages lack what they depend on, but apt-get -f install would remove "
                           f"{', '.join(removals)}: leaving it as it is; the install may fail")
            return
        self._log(app, "An earlier install stopped half-way and left packages without what they depend on: "
                       "finishing it first with apt-get -f install")
        if _stream(APT_FIX, lambda line: self._log(app, line), env=dict(RECIPE_ENV)) != 0:
            self._log(app, "apt-get -f install could not finish it; the install may fail")

    def _with_debconf_retry(self, app: App, work: Callable[[], None], installs: bool) -> None:
        """work(); when it installs and failed while another program kept debconf's database locked, work() once more
        after waiting for it."""

        try:
            work()
        except Exception:
            # A package that asks a debconf question (the Microsoft fonts) fails while another program keeps
            # debconf's database locked; most apps install meanwhile, so only a failure that says so waits
            # for it, and tries once more.
            if not installs or not self.dpkg_errors.debconf_locked:
                raise
            self._wait_for_debconf(app)
            self._log(app, "debconf is free again; trying once more")
            self.dpkg_errors = DpkgErrors()
            work()

    def _installed_now(self, app: App) -> bool:
        try:
            return app.id in self.installed_apps(self.catalog)
        except Exception:  # noqa: BLE001 - a failed check only means the failure stands
            return False

    def run_one(self, app: App, action: str) -> bool:
        self.dpkg_errors = DpkgErrors()
        try:
            if app.preinstalled:
                raise RuntimeError(f"{app.name} comes with CaramOS")
            method = {"recipe": self._recipe, "apt": self._apt, "flatpak": self._flatpak, "web": self._web}[app.method]
            if app.method != "flatpak" or action == "install":
                self._repair_package_scripts(app)
                self._finish_interrupted_dpkg(app)
                self._fix_broken_dependencies(app)
            self._with_debconf_retry(app, lambda: method(app, action), action == "install")
        except Exception as exc:  # report and carry on with the next app
            broken = tuple(self.dpkg_errors.packages)
            # apt-get also configures every package dpkg left unfinished; one that keeps failing (an NVIDIA
            # driver whose module does not build, ticket H-1094) fails each install, though the app was installed.
            if action == "install" and broken and self._installed_now(app):
                self._log(app, f"{app.name} is installed; dpkg could not finish other packages: {', '.join(broken)}")
                self.emit("done", id=app.id, ok=True)
                return True
            self.emit("done", id=app.id, **self._failure_fields(exc))
            return False
        self.emit("done", id=app.id, ok=True)
        return True

    def run_flathub(self, action: str, app_id: str) -> int:
        """flathub-install / flathub-remove: one Flathub app the catalog does not have (an install link)."""

        if action not in FLATHUB_ACTIONS or not is_flathub_id(app_id):
            raise UsageError(f"invalid Flathub action or app id: {action} {app_id!r}")
        app = flathub_app(app_id, name=app_id, summary="", size_mb=1)
        verb = FLATHUB_ACTIONS[action]
        self.emit("start", id=app_id, index=1, total=1, action=verb)
        ok = self.run_one(app, verb)
        self.emit("finished", ok=ok, failed=[] if ok else [app_id])
        return EXIT_OK if ok else EXIT_FAILED

    def run(self, action: str, ids: list[str]) -> int:
        failed = self._run_ids(action, ids)
        self.emit("finished", ok=not failed, failed=failed)
        return EXIT_FAILED if failed else EXIT_OK

    def _run_ids(self, action: str, ids: list[str]) -> list[str]:
        """install or remove of these catalog apps, one after the other, without the finished event (run and batch
        write it): the ids that failed."""

        failed = []
        for index, app_id in enumerate(ids, 1):
            app = self.catalog.apps.get(app_id)
            if app is None:
                self.emit("done", id=app_id, ok=False, error="unknown app")
                failed.append(app_id)
                continue
            self.emit("start", id=app_id, index=index, total=len(ids), action=action)
            if not self.run_one(app, action):
                failed.append(app_id)
        return failed

    def dispatch(self, request: helper_actions.Request) -> int:
        """Runs a request of helper_actions.parse_request. install, remove and flathub-install or flathub-remove of
        one app run as they always did, and their history record is written once they return."""

        action, args = request.action, list(request.args)
        if action in ("install", "remove") or (action in FLATHUB_ACTIONS and len(args) == 1):
            code = self.run(action, args) if action in ("install", "remove") else self.run_flathub(action, args[0])
            self._record(action, args, code == EXIT_OK)
            return code
        if action in helper_actions.PACKAGE_VERBS:
            return self.run_packages(action, args)
        if action in helper_actions.FLATHUB_VERBS:
            return self.run_flathub_many(action, args)
        if action == "recipe-reinstall" and len(args) == 1:
            return self.run_recipe_reinstall(args[0])
        if action == "service" and len(args) == 2:
            return self.run_service(args[0], args[1])
        if action == "service-log" and len(args) == 1:
            return self.run_service_log(args[0])
        if action == "apt-refresh" and not args:
            return self.run_apt_refresh()
        if action == "apt-clean" and not args:
            return self.run_apt_clean()
        if action == "flatpak-unused" and args:
            return self.run_flatpak_unused(list(args))
        if action == "batch":
            return self.run_batch(helper_actions.batch_items(args))
        if action == "deb-install" and len(args) == 3:
            return self.run_deb_file(*args)
        if action == "appimage-install" and len(args) == 3:
            return self.run_appimage_file(*args)
        if action == "appimage-remove" and len(args) == 1:
            return self.run_appimage_remove(args[0])
        raise UsageError(helper_actions.USAGE)

    def _finish(self, failed: list[str]) -> int:
        self.emit("finished", ok=not failed, failed=failed)
        return EXIT_FAILED if failed else EXIT_OK

    def _record(self, action: str, items: list[str], ok: bool, log_id: str = "") -> None:
        """The command's line in history.jsonl (history.py lists the updates from it). A line that cannot be written
        is only logged: it never changes what the command did or reports."""

        record = {"time": datetime.now().astimezone().isoformat(timespec="seconds"), "action": action,
                  "items": list(items), "ok": ok}
        try:
            history.append_record(record, self.history_file)
        except OSError as exc:
            self.emit("log", id=log_id or (items[0] if items else "packages"),
                      line=f"Could not write {self.history_file}: {exc}")

    def _failure_fields(self, exc: Exception) -> dict:
        """The fields of the done event of a failure: its reason, and the code and packages the App Center explains it
        with (an InstallError's, or the packages dpkg could not configure)."""

        fields: dict = {"ok": False, "error": str(exc)}
        if isinstance(exc, InstallError) and exc.code:
            fields.update(code=exc.code, packages=list(exc.packages))
            if exc.system:
                fields["system"] = list(exc.system)
        elif isinstance(exc, local_install.FileInstallError):
            fields["code"] = exc.code
        elif (trouble := trouble_of(f"error: {exc}") or self.dpkg_errors.trouble) == "disk-full" or (
                trouble and not self.dpkg_errors.packages):
            fields["code"] = trouble
        elif self.dpkg_errors.packages:
            fields.update(code="broken-packages", packages=list(self.dpkg_errors.packages))
        return fields

    def _attempt(self, app: App, work: Callable[[], None]) -> bool:
        """work() for app; a failure is the app's done event, with run_one's fields."""

        self.dpkg_errors = DpkgErrors()
        try:
            work()
        except Exception as exc:  # noqa: BLE001 - reported, and the run goes on
            self.emit("done", id=app.id, **self._failure_fields(exc))
            return False
        return True

    def _single(self, app: App, action: str, work: Callable[[], None]) -> bool:
        """One item: its start, work() and its done event."""

        self.emit("start", id=app.id, index=1, total=1, action=action)
        ok = self._attempt(app, work)
        if ok:
            self.emit("done", id=app.id, ok=True)
        return ok

    # pkg-upgrade, pkg-reinstall, pkg-remove, pkg-install

    def run_packages(self, verb: str, pkgs: list[str]) -> int:
        """Exactly these packages, in one apt-get run; the events have the id "packages", each package its done."""

        if verb not in helper_actions.PACKAGE_VERBS:
            raise UsageError(f"unknown package verb {verb!r}")
        helper_actions.check_values(verb, pkgs)
        return self._finish(self._packages_group(verb, list(pkgs)))

    def _packages_group(self, verb: str, pkgs: list[str]) -> list[str]:
        job = helper_actions.stand_in("packages")
        self.emit("start", id=job.id, index=1, total=1, action=verb)
        results = self._package_results(job, verb, pkgs)
        for name in pkgs:
            self.emit("done", id=name, **results[name])
        failed = [name for name in pkgs if not results[name]["ok"]]
        self._record(verb, pkgs, not failed, job.id)
        return failed

    def _package_results(self, job: App, verb: str, pkgs: list[str]) -> dict[str, dict]:
        """The done fields of each package. Checked again as root once dpkg is in order (helper_actions.
        validate_packages), so a request that no longer fits the computer, or that the window would never send,
        runs nothing."""

        self.dpkg_errors = DpkgErrors()
        try:
            self._repair_package_scripts(job)
            self._finish_interrupted_dpkg(job)
            self._fix_broken_dependencies(job)
            if verb == "pkg-remove":
                # Spec 7.7 step 4: the last check runs right before the removal. Once the lock is free, the package
                # database is read, the removal simulated again, and run at once without waiting for the lock again
                # (helper_actions.apt_command): what another program changed meanwhile is never removed unchecked.
                self._wait_for_dpkg_lock(job)
            packages = self.read_packages()
            locks = self.load_protected()
            ctx = helper_actions.lock_context(packages, locks, self.kernel_release())
            # Before apt-get update: a request the helper refuses runs nothing.
            code = helper_actions.validate_packages(verb, pkgs, packages, locks, ctx, self.query)
            if code:
                return {name: helper_actions.refusal(code) for name in pkgs}
            if verb != "pkg-remove":
                self._update_lists_once(job)
            # On the fresh lists, as the run itself: what apt would remove, or install or upgrade along (R42b).
            kept, refused = (helper_actions.split_no_remove(
                verb, pkgs, self.query, blocked=lambda name: helper_actions.upgrade_blocked(locks, name))
                if verb in helper_actions.NO_REMOVE_VERBS else (list(pkgs), {}))
            results = {name: helper_actions.refusal(code) for name, code in refused.items()}
            if kept:
                before = (helper_actions.read_auto_marks(self.extended_states)
                          if verb in helper_actions.KEEP_AUTO_VERBS else set())
                try:
                    along = (helper_actions.companions(kept, packages, self.query, self.system_language())
                             if verb == "pkg-install" else [])
                    results.update(self._apt_run(job, verb, kept, packages, along))
                finally:  # also after a failed run: part of it may have gone through
                    self._restore_auto_marks(job, kept, before)
            return results
        except Exception as exc:  # noqa: BLE001 - every package of the run fails with the reason
            fields = self._failure_fields(exc)
            return {name: dict(fields) for name in pkgs}

    def _apt_run(self, job: App, verb: str, pkgs: list[str], before: dict[str, pkgdb.Package],
                 along: Sequence[str] = ()) -> dict[str, dict]:
        """along: installed in the same run, without a result of their own (helper_actions.companions)."""

        lines: list[str] = []
        code = 0

        def on_line(line: str) -> None:
            if self._apt_line(job, line):
                lines.append(line)

        # A reinstall names the installed versions: without them apt-get takes a newer one (ruling R49).
        args = helper_actions.pinned(pkgs, before) if verb == "pkg-reinstall" else pkgs
        command = helper_actions.apt_command(verb, [*args, *along])

        def attempt() -> None:
            nonlocal code
            lines.clear()
            code = _stream(command, on_line, env=dict(RECIPE_ENV))
            if code != 0:
                raise AptFailed(f"apt-get exited with {code}")

        with contextlib.suppress(AptFailed):  # the results below tell what a failed run still did
            self._with_debconf_retry(job, attempt, verb != "pkg-remove")
        self._progress(job, 100)
        # apt-get says so of an installed version it cannot download again, and goes on (exit 0).
        unavailable = helper_actions.reinstall_unavailable(lines, pkgs) if verb == "pkg-reinstall" else []
        if code == 0:
            return {name: helper_actions.refusal("reinstall-unavailable") if name in unavailable else {"ok": True}
                    for name in pkgs}
        # dpkg goes on with the other packages when one cannot be configured (ticket H-1094): what apt-get still did
        # is done.
        after = self.read_packages()
        broken = list(self.dpkg_errors.packages)
        results: dict[str, dict] = {}
        failure = RuntimeError(f"apt-get {verb.removeprefix('pkg-')} failed")
        for name in pkgs:
            if name in unavailable:
                results[name] = helper_actions.refusal("reinstall-unavailable")
            elif helper_actions.action_done(verb, name, before, after, broken):
                results[name] = {"ok": True}
            else:
                results[name] = self._failure_fields(failure)
        if broken and any(result["ok"] for result in results.values()):
            self._log(job, f"dpkg could not finish other packages: {', '.join(broken)}")
        return results

    def _restore_auto_marks(self, job: App, pkgs: list[str], before: set[str]) -> None:
        """apt-mark auto for the packages that lost apt's automatic mark in the run (helper_actions.KEEP_AUTO_VERBS).
        No command when none did. A failure is one log line: the packages' results stay as they are."""

        if not before:
            return
        lost = helper_actions.lost_auto_marks(pkgs, before, helper_actions.read_auto_marks(self.extended_states))
        if not lost:
            return
        output: list[str] = []
        try:
            code = _stream(helper_actions.apt_mark_auto_command(lost), output.append, env=dict(RECIPE_ENV))
        except OSError as exc:
            code, output = -1, [str(exc)]
        if code == 0:
            for line in output:
                self._log(job, line)
            return
        reason = next((line.strip() for line in reversed(output) if line.strip()), f"exit code {code}")
        self._log(job, f"apt-mark could not mark {', '.join(lost)} as automatically installed again: {reason}")

    # flathub-install, flathub-remove, flathub-update, flathub-reinstall of several apps

    def run_flathub_many(self, verb: str, ids: list[str]) -> int:
        """Apps of the system Flatpak installation, from Flathub; the events have each app's id."""

        if verb not in helper_actions.FLATHUB_VERBS:
            raise UsageError(f"unknown Flathub verb {verb!r}")
        helper_actions.check_values(verb, ids, MAX_APPS)
        return self._finish(self._flathub_group(verb, list(ids)))

    def _flathub_group(self, verb: str, ids: list[str]) -> list[str]:
        installed = self.flatpak_apps() if verb not in FLATHUB_ACTIONS else set()
        failed = []
        for index, app_id in enumerate(ids, 1):
            app = flathub_app(app_id, name=app_id, summary="", size_mb=1)
            self.emit("start", id=app_id, index=index, total=len(ids), action=verb)
            if verb in FLATHUB_ACTIONS:
                ok = self.run_one(app, FLATHUB_ACTIONS[verb])
            elif app_id not in installed:
                self.emit("done", id=app_id, **helper_actions.refusal("not-installed"))
                ok = False
            else:
                ok = self._attempt(app, lambda: self._flatpak_again(app, verb))
                if ok:
                    self.emit("done", id=app_id, ok=True)
            if not ok:
                failed.append(app_id)
        self._record(verb, ids, not failed, ids[0])
        return failed

    def _flatpak_again(self, app: App, verb: str) -> None:
        """flathub-update or flathub-reinstall of an app the system installation has."""

        if verb == "flathub-reinstall":
            self._ensure_flathub(app)  # it reinstalls from Flathub
        if _stream(helper_actions.flatpak_command(verb, app.id), lambda line: self._log(app, line),
                   env=dict(RECIPE_ENV)) != 0:
            raise RuntimeError(f"flatpak could not {verb.removeprefix('flathub-')} {app.id}")
        self._progress(app, 100)

    # recipe-reinstall

    def run_recipe_reinstall(self, app_id: str) -> int:
        """A recipe's install again (helper_actions.REINSTALL_STEPS)."""

        helper_actions.check_values("recipe-reinstall", [app_id], 1)
        return self._finish(self._recipe_group([app_id]))

    def _recipe_group(self, ids: list[str]) -> list[str]:
        failed = [app_id for index, app_id in enumerate(ids, 1)
                  if not self._reinstall_recipe(app_id, index, len(ids))]
        self._record("recipe-reinstall", ids, not failed, ids[0])
        return failed

    def _reinstall_recipe(self, app_id: str, index: int, total: int) -> bool:
        app = self.catalog.apps.get(app_id)
        if app is None:
            self.emit("done", id=app_id, ok=False, error="unknown app")
            return False
        if app.method != "recipe":
            self.emit("done", id=app_id, ok=False, error=f"{app.name} is not installed by a recipe")
            return False
        self.emit("start", id=app_id, index=index, total=total, action="recipe-reinstall")
        if helper_actions.reinstall_steps(app.recipe)[0] == "remove" and not self._attempt(
                app, lambda: self._recipe_remove_first(app)):
            return False
        return self.run_one(app, "install")

    def _recipe_remove_first(self, app: App) -> None:
        self._repair_package_scripts(app)
        self._finish_interrupted_dpkg(app)
        self._fix_broken_dependencies(app)
        self._log(app, f"{app.name} cannot be installed twice: removing it first")
        self._recipe(app, "remove")

    # service, service-log

    def run_service(self, verb: str, unit: str) -> int:
        """systemctl start, stop, restart, enable or disable of a loaded unit that is installed to be enabled or
        disabled. A unit of protected.json's lock list (by the name asked for or its own name, never by its other
        aliases) is only started, when it is meant to run (helper_actions.service_allowed)."""

        if verb not in helper_actions.SERVICE_VERBS or not helper_actions.is_unit_name(unit):
            raise UsageError(f"invalid service verb or unit: {verb} {unit!r}")
        job = helper_actions.stand_in(unit)
        ok = self._single(job, f"service-{verb}", lambda: self._service(job, verb, unit))
        self._record(f"service-{verb}", [unit], ok, unit)
        return self._finish([] if ok else [unit])

    def _check_unit(self, unit: str) -> None:
        if self.query(helper_actions.load_state_command(unit)).rstrip("\n") != "loaded":
            raise InstallError(f"systemd has not loaded {unit}", code="unknown-unit")

    def _service(self, job: App, verb: str, unit: str) -> None:
        self._check_unit(unit)
        unit_id = self.query(helper_actions.id_command(unit)).strip()
        if not helper_actions.is_unit_name(unit_id):   # empty or garbled: the Id half of the lock check fails closed
            raise InstallError(f"systemd could not say what {unit} is", code="unknown-unit")
        file_state = self.query(helper_actions.unit_file_state_command(unit)).strip()
        locks = self.load_protected()
        locked = any(locks.service_lock(name) for name in {unit, unit_id})
        if not helper_actions.service_allowed(verb, file_state, locked):
            if locked:
                raise InstallError(f"the system needs {unit}: it can only be started, when it is enabled",
                                   code="locked")
            raise InstallError(f"{unit} is not a unit people start or stop (its unit file state is "
                               f"{file_state or 'empty'})", code="locked")
        if _stream(helper_actions.service_command(verb, unit), lambda line: self._log(job, line),
                   env=dict(RECIPE_ENV)) != 0:
            raise RuntimeError(f"systemctl {verb} {unit} failed")

    def run_service_log(self, unit: str) -> int:
        """The unit's last 200 journal lines, one log event each."""

        if not helper_actions.is_unit_name(unit):
            raise UsageError(f"invalid unit: {unit!r}")
        job = helper_actions.stand_in(unit)
        ok = self._single(job, "service-log", lambda: self._service_log(job, unit))
        self._record("service-log", [unit], ok, unit)
        return self._finish([] if ok else [unit])

    def _service_log(self, job: App, unit: str) -> None:
        self._check_unit(unit)
        if _stream(helper_actions.journal_command(unit), lambda line: self._log(job, line), env=dict(RECIPE_ENV)) != 0:
            raise RuntimeError(f"journalctl could not read the journal of {unit}")

    # apt-refresh

    def run_apt_refresh(self) -> int:
        """apt-get update; the events have the id "packages"."""

        job = helper_actions.stand_in("packages")
        ok = self._single(job, "apt-refresh", lambda: self._apt_refresh(job))
        self._record("apt-refresh", [], ok, job.id)
        return self._finish([] if ok else [job.id])

    def _apt_refresh(self, job: App) -> None:
        if _stream(list(APT_UPDATE), lambda line: self._log(job, line), env=dict(RECIPE_ENV)) != 0:
            raise InstallError("apt-get update reported errors", code="refresh-errors")
        self.apt_updated = True

    # apt-clean

    def run_apt_clean(self) -> int:
        """apt-get clean: the package files apt downloaded go (the Cleanup page); the events have the id "packages"."""

        job = helper_actions.stand_in("packages")
        ok = self._single(job, "apt-clean", lambda: self._apt_clean(job))
        self._record("apt-clean", [], ok, job.id)
        return self._finish([] if ok else [job.id])

    def _apt_clean(self, job: App) -> None:
        if _stream(list(APT_CLEAN), lambda line: self._log(job, line), env=dict(RECIPE_ENV)) != 0:
            raise InstallError("apt-get clean reported errors", code="clean-errors")

    # flatpak-unused

    def run_flatpak_unused(self, refs: list[str]) -> int:
        """System Flatpak runtimes the Cleanup page found unused, in one flatpak run; the events have the id
        "flatpak-runtimes". Checked again here: all of them must be unused for flatpak itself, or none goes."""

        job = helper_actions.stand_in("flatpak-runtimes")
        self.emit("start", id=job.id, index=1, total=1, action="flatpak-unused")
        unused = {ref for ref, _size in self.unused_runtimes()}
        if any(ref not in unused for ref in refs):
            self.emit("done", id=job.id, **helper_actions.refusal("in-use"))
            ok = False
        else:
            ok = self._attempt(job, lambda: self._flatpak_unused(job, refs))
            if ok:
                self.emit("done", id=job.id, ok=True)
        self._record("flatpak-unused", refs, ok, job.id)
        return self._finish([] if ok else [job.id])

    def _flatpak_unused(self, job: App, refs: list[str]) -> None:
        command = [str(flatpak_ops.FLATPAK), "uninstall", "--system", "--noninteractive", "-y", "--", *refs]
        if _stream(command, lambda line: self._log(job, line), env=dict(RECIPE_ENV)) != 0:
            raise InstallError("flatpak could not remove the runtimes", code="clean-errors")
        self._progress(job, 100)

    # batch

    def run_batch(self, items: list[tuple[str, str]]) -> int:
        """Several groups for one password (polkit keeps it about 5 minutes): the groups in BATCH_VERBS order, each run
        and recorded as the verb alone, then one finished event."""

        groups = helper_actions.batch_groups(items)
        failed: list[str] = []
        for verb, values in groups:
            if verb == "install":
                group_failed = self._run_ids("install", values)
                self._record("install", values, not group_failed)
            elif verb in helper_actions.FLATHUB_VERBS:
                group_failed = self._flathub_group(verb, values)
            elif verb in helper_actions.PACKAGE_VERBS:
                group_failed = self._packages_group(verb, values)
            else:
                group_failed = self._recipe_group(values)
            failed.extend(group_failed)
        return self._finish(failed)


    # Installer files a person opened (local_install.py) ------------------------------------------------------------

    def _file_job(self, action: str, record_action: str, work: Callable[[App], tuple[str, str]]) -> int:
        """One installer file's run: its start, work(job) -> (the item to record, its name), its done event, the
        history record (with the name: History shows it, as the catalog does not know the app) and finished."""

        job = helper_actions.stand_in(FILE_JOB)
        self.emit("start", id=job.id, index=1, total=1, action=action)
        found: list[tuple[str, str]] = []
        ok = self._attempt(job, lambda: found.append(work(job)))
        if ok:
            self._progress(job, 100)
            self.emit("done", id=job.id, ok=True)
        if found:
            item, name = found[0]
            record = {"time": datetime.now().astimezone().isoformat(timespec="seconds"), "action": record_action,
                      "items": [item], "ok": ok, "name": name}
            try:
                history.append_record(record, self.history_file)
            except OSError as exc:
                self._log(job, f"Could not write {self.history_file}: {exc}")
        return self._finish([] if ok else [job.id])

    def _prepare_apt(self, job: App) -> None:
        self._repair_package_scripts(job)
        self._finish_interrupted_dpkg(job)
        self._fix_broken_dependencies(job)
        self._wait_for_system_updates(job)

    def _apt_with_fresh_lists(self, job: App, command: list[str]) -> None:
        """An apt-get run that installs; when it failed because the package lists are out of date (a package Ubuntu
        replaced: 404), apt-get update once and the same run again (App Center 1.4.1's retry, PR #104). apt-get
        downloads everything before dpkg starts, so the failed run changed nothing."""

        lines: list[str] = []

        def on_line(line: str) -> None:
            if self._apt_line(job, line):
                lines.append(line)

        def attempt() -> None:
            lines.clear()
            if _stream(command, on_line, env=dict(RECIPE_ENV)) != 0:
                if not self.apt_updated and any(mark in line for line in lines for mark in STALE_LISTS):
                    self._log(job, "apt's package lists are out of date; reading them again (apt-get update)")
                    self._update_lists_once(job)
                    lines.clear()
                    if _stream(command, on_line, env=dict(RECIPE_ENV)) == 0:
                        return
                raise RuntimeError("apt-get install failed")

        self._with_debconf_retry(job, attempt, True)

    def run_deb_file(self, path: str, sha256: str, relation: str) -> int:
        """deb-install: the .deb the page showed (its sha256), installed by apt-get with what it needs. relation is what
        the page offered (local_files.DEB_*): a computer that changed meanwhile refuses ("changed"). Like pkg-install it
        never removes anything (--no-remove) and never installs a kernel, a graphics driver or a package of the Update
        Center (no-upgrade)."""

        def work(job: App) -> tuple[str, str]:
            copy = local_install.take_copy(path, sha256, ".deb")
            try:
                # The whole file is read (as the page did): the name its menu entry gives the app is History's name.
                deb = local_files.read_deb(copy)
                if deb.architecture not in local_files.native_architectures():
                    raise InstallError(f"{deb.package} is made for {deb.architecture}", code="architecture")
                now = local_files.relation_of(deb.version, local_files.installed_version(deb.package))
                if now != relation:
                    raise InstallError(f"{deb.package} is {now} now, the page showed {relation}", code="changed")
                locks = self.load_protected()
                if helper_actions.upgrade_blocked(locks, deb.package):
                    raise InstallError(f"{deb.package} is installed with the system updates", code="no-upgrade")
                self._prepare_apt(job)
                flags = local_files.install_flags(relation)
                simulation = [*protected.APT_SIM, "install", "--no-remove", *flags, "--", str(copy)]
                code, output = _run_status(simulation)
                if code != 0 and not self.apt_updated:
                    self._update_lists_once(job)
                    code, output = _run_status(simulation)
                if code != 0:
                    for line in output.splitlines()[-12:]:
                        self._log(job, line)
                    raise InstallError(f"apt-get cannot install {deb.package}", code="unmet")
                if any(helper_actions.upgrade_blocked(locks, name)
                       for name in helper_actions.simulated_installs(output)):
                    raise InstallError(f"{deb.package} would install a kernel or a driver", code="no-upgrade")
                self._log(job, f"Installing {deb.package} {deb.version} from {deb.file_name}")
                self._apt_with_fresh_lists(job, [*APT_BASE, "install", "--no-remove", *flags, "--", str(copy)])
                return deb.package, deb.title
            finally:
                local_install.drop_copy(copy)

        return self._file_job("install", "deb-install", work)

    def run_appimage_file(self, path: str, sha256: str, file_id: str) -> int:
        """appimage-install: the AppImage the page showed, in /opt/caramos-apps/<file-id> with its menu entry; the
        FUSE 2 library first when its runtime needs it and the computer lacks it."""

        place = local_install.Placement(file_id)

        def work(job: App) -> tuple[str, str]:
            copy = local_install.take_copy(path, sha256, ".AppImage")
            try:
                image = local_files.read_appimage(copy, with_sha=False)
                if image.file_id != file_id:
                    raise InstallError(f"the file is {image.file_id} now, the page showed {file_id}", code="changed")
                if image.needs_fuse2 and not local_files.installed_version(local_install.FUSE2_PACKAGE):
                    self._log(job, f"{image.name} needs {local_install.FUSE2_PACKAGE} to start: installing it")
                    self._prepare_apt(job)
                    self._apt_with_fresh_lists(job, [*APT_BASE, "install", "--no-remove", "--",
                                                     local_install.FUSE2_PACKAGE])
                self._progress(job, 60)
                local_install.install_appimage(copy, image, place, sha256=sha256, run=self._file_run,
                                               say=lambda line: self._log(job, line))
                return file_id, image.name
            finally:
                local_install.drop_copy(copy)

        return self._file_job("install", "appimage-install", work)

    def run_appimage_remove(self, file_id: str) -> int:
        place = local_install.Placement(file_id)

        def work(job: App) -> tuple[str, str]:
            name = local_install.read_state(place).get("name") or file_id
            local_install.remove_appimage(place, run=self._file_run, say=lambda line: self._log(job, line))
            return file_id, str(name)

        return self._file_job("remove", "appimage-remove", work)

    @staticmethod
    def _file_run(args: list[str]) -> int:
        return _run_status(args)[0]


def main(argv: list[str] | None = None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    try:
        request = helper_actions.parse_request(argv)
    except UsageError as exc:
        print(exc, file=sys.stderr)
        return EXIT_USAGE
    if os.geteuid() != 0:
        print("caramos-app-center-helper must run as root (through pkexec)", file=sys.stderr)
        return EXIT_USAGE
    try:
        catalog = load_catalog(CATALOG_FILE, RECIPE_DIR)
    except CatalogError as exc:
        print(exc, file=sys.stderr)
        return EXIT_FAILED
    with LOCK_FILE.open("w") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            print("another App Center installation is running", file=sys.stderr)
            return EXIT_FAILED
        return Helper(catalog).dispatch(request)
