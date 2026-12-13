"""Actions that need no password and so never go through the root helper: start at login, Flatpaks installed for this
account only, this account's own services, logs, the size of an app's data and removing an AppImage from the person's
own home. Plain functions, no GTK; the Installed page calls them from worker threads.

Every command is an argument list (no shell), with -- before the names, and a name is checked before anything runs.
A runner takes the arguments and returns (exit code, output); tests pass fakes, so no real flatpak or systemctl runs.
`make run` (the fake helper over the scan fixture) shows the fixture, not this computer: there, no command runs and
no file is written or deleted, and every action reports success."""

from __future__ import annotations

import os
import re
import subprocess
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from . import desktop_files, units
from .desktop_files import AutostartItem
from .links import is_flathub_id
from .model import Entry

# Output is parsed, so the words must not be translated.
ENV = {**os.environ, "LANG": "C.UTF-8", "LC_ALL": "C.UTF-8"}
READ_TIMEOUT = 30
ACTION_TIMEOUT = 900
MAX_FILES = 100_000
SCOPES = ("system", "user")
FLATPAK_VERBS = ("uninstall", "update", "reinstall")
SYSTEMCTL_VERBS = ("start", "stop", "restart", "enable", "disable")
JOURNAL_LINES = "200"
# journalctl says these on stderr when the person may not read the journal.
UNREADABLE_MARKS = ("No journal files were found", "insufficient permissions", "not seeing messages from other users")
LOG_LINE = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}")  # short-iso; the hints and "-- No entries --" are not
ZALO_CATALOG_PREFIX = "zalo"
FAKE_ENV = "CARAMOS_APP_CENTER_FAKE_HELPER"

Run = Callable[[list[str]], tuple[int, str]]


def _fake() -> bool:
    return os.environ.get(FAKE_ENV) == "1"


def run_command(args: list[str]) -> tuple[int, str]:
    """(exit code, stdout); -1 and "" when the command cannot start or takes too long."""

    if _fake():
        return 0, ""
    try:
        done = subprocess.run(args, check=False, capture_output=True, text=True, errors="replace", env=ENV,
                              timeout=ACTION_TIMEOUT)
    except (OSError, subprocess.TimeoutExpired):
        return -1, ""
    return done.returncode, done.stdout


def run_merged(args: list[str]) -> tuple[int, str]:
    """Like run_command with stderr merged in: journalctl's permission hints are on stderr."""

    if _fake():
        return 0, ""
    try:
        done = subprocess.run(args, check=False, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
                              errors="replace", env=ENV, timeout=READ_TIMEOUT)
    except (OSError, subprocess.TimeoutExpired):
        return -1, ""
    return done.returncode, done.stdout


def _unit_ok(unit: object) -> bool:
    return isinstance(unit, str) and len(unit) <= units.MAX_ACTION_UNIT and bool(units.ACTION_UNIT_RE.fullmatch(unit))


def _systemctl(scope: str) -> list[str]:
    return ["systemctl", "--user"] if scope == "user" else ["systemctl"]


# --- start at login

def toggle_autostart(item: AutostartItem, enabled: bool, home: Path) -> None:
    if not _fake():
        desktop_files.set_autostart(item, enabled, home / ".config" / "autostart",
                                    desktop_files.desktop_names(os.environ), home=home)


# --- Flatpaks of this account

def flatpak_user(verb: str, app_id: str, run: Run = run_command) -> bool:
    """uninstall, update or reinstall of a Flatpak installed with --user. Never the system installation: that is the
    root helper's."""

    if verb not in FLATPAK_VERBS or not is_flathub_id(app_id):
        return False
    quiet = ["--user", "-y", "--noninteractive"]
    if verb == "uninstall":
        if run(["flatpak", verb, *quiet, "--", app_id])[0] != 0:
            return False
        # The account's runtimes no app of its own uses any more (flatpak's own check, only this account's
        # installation): the last app leaves 1-2 GB of them otherwise. The app is gone either way.
        run(["flatpak", "uninstall", *quiet, "--unused"])
        return True
    if verb != "reinstall":
        return run(["flatpak", verb, *quiet, "--", app_id])[0] == 0
    code, origin = run(["flatpak", "info", "--user", "--show-origin", "--", app_id])
    remote = origin.strip().splitlines()[0].strip() if code == 0 and origin.strip() else ""
    if not remote or remote.startswith("-") or not remote.replace("-", "").replace("_", "").replace(".", "").isalnum():
        remote = "flathub"
    return run(["flatpak", "install", *quiet, "--reinstall", remote, app_id])[0] == 0


# --- services of this account

def systemctl_user(verb: str, unit: str, run: Run = run_command) -> bool:
    if verb not in SYSTEMCTL_VERBS or not _unit_ok(unit):
        return False
    return run(["systemctl", "--user", verb, "--", unit])[0] == 0


def read_journal(unit: str, scope: str, run: Run = run_merged) -> tuple[list[str], bool]:
    """The last 200 lines and whether the person could read them. No lines plus a permission hint, or a failed
    command with no lines, is (lines, False)."""

    if scope not in SCOPES or not _unit_ok(unit):
        return [], False
    args = ["journalctl", *(["--user"] if scope == "user" else []), "-u", unit, "-n", JOURNAL_LINES, "-o", "short-iso",
            "--no-pager"]
    code, output = run(args)
    lines = [line for line in output.splitlines() if LOG_LINE.match(line)]
    if lines:
        return lines, True
    if code != 0 or any(mark in output for mark in UNREADABLE_MARKS):
        return [], False
    return [], True


@dataclass(frozen=True)
class UnitDetails:
    active: str
    sub: str
    since: datetime | None
    result: str
    file_state: str
    unit_id: str = ""  # the unit's own name (systemd's Id): the helper locks a unit by it, never by its other aliases


def _since(text: str) -> datetime | None:
    """`--timestamp=unix` prints @seconds; nothing or 0 when the unit never ran."""

    try:
        seconds = int(text.strip().lstrip("@"))
    except ValueError:
        return None
    if seconds <= 0:
        return None
    try:
        return datetime.fromtimestamp(seconds)
    except (OverflowError, OSError, ValueError):
        return None


def unit_details(unit: str, scope: str, run: Run = run_command) -> UnitDetails:
    blank = UnitDetails("", "", None, "", "")
    if scope not in SCOPES or not _unit_ok(unit):
        return blank
    code, output = run([*_systemctl(scope), "show", "-p",
                        "ActiveState,SubState,ActiveEnterTimestamp,Result,UnitFileState,Id", "--timestamp=unix",
                        "--", unit])
    if code != 0:
        return blank
    values: dict[str, str] = {}
    for line in output.splitlines():
        key, sep, value = line.partition("=")
        if sep:
            values[key] = value.strip()
    return UnitDetails(values.get("ActiveState", ""), values.get("SubState", ""),
                       _since(values.get("ActiveEnterTimestamp", "")), values.get("Result", ""),
                       values.get("UnitFileState", ""), values.get("Id", ""))


# --- files in the person's home

def data_size(entry: Entry, home: Path) -> int | None:
    """Bytes in ~/.var/app/<Flatpak id>, or ~/.config/Zalo for Zalo; None when there is no such folder, it cannot be
    read, or it holds more than MAX_FILES files (a huge folder must not hang the page). Symlinks are not followed."""

    if entry.flatpak_id:
        if not is_flathub_id(entry.flatpak_id):
            return None
        folder = home / ".var" / "app" / entry.flatpak_id
    elif entry.catalog_id.startswith(ZALO_CATALOG_PREFIX):
        folder = home / ".config" / "Zalo"
    else:
        return None
    if folder.is_symlink() or not folder.is_dir():
        return None
    total = 0
    count = 0
    pending = [str(folder)]
    try:
        while pending:
            with os.scandir(pending.pop()) as scan:
                for item in scan:
                    count += 1
                    if count > MAX_FILES:
                        return None
                    if item.is_symlink():
                        continue
                    if item.is_dir(follow_symlinks=False):
                        pending.append(item.path)
                    else:
                        total += item.stat(follow_symlinks=False).st_size
    except OSError:
        return None
    return total


def _inside(path: str, root: str) -> str | None:
    """The resolved path when the path is not itself a symlink (unlink would reach its target) and it lies strictly
    inside root and is a regular file, else None. A symlinked parent folder is fine."""

    if os.path.islink(path):
        return None
    real = os.path.realpath(path)
    if not real.startswith(root + os.sep) or not os.path.isfile(real):
        return None
    return real


def _home_launchers(entry: Entry, root: str) -> list[str] | None:
    """The entry's launchers in ~/.local/share/applications (one that is not there is a launcher of the system, not
    ours to remove); None when a launcher id is not a plain desktop file name."""

    apps = os.path.join(root, ".local", "share", "applications")
    found = []
    for desktop_id in entry.launchers:
        if "/" in desktop_id or ".." in desktop_id or not desktop_id.endswith(".desktop"):
            return None
        path = os.path.join(apps, desktop_id)
        if os.path.lexists(path):
            found.append(path)
    return found


def appimage_launchers(entry: Entry, home: Path) -> list[str]:
    """The launchers remove_user_appimage deletes with the file, for the removal dialog to name them."""

    return _home_launchers(entry, os.path.realpath(home)) or []


def remove_user_appimage(entry: Entry, home: Path) -> bool:
    """Delete an AppImage the person keeps in their own home, and its launchers in ~/.local/share/applications. All
    paths are checked first, and one that fails refuses the whole removal with nothing deleted: a name that does not
    end in .AppImage (any case), a path or launcher that is itself a symlink, or one that resolves outside home or is
    not a regular file. An OSError while unlinking (after the checks) can leave a partial removal; it returns False."""

    if not entry.appimage or not entry.appimage.lower().endswith(".appimage"):
        return False
    if _fake():
        return True
    root = os.path.realpath(home)
    image = _inside(entry.appimage, root)
    if image is None:
        return False
    launchers = _home_launchers(entry, root)
    if launchers is None:
        return False
    targets = [image]
    for path in launchers:
        real = _inside(path, root)
        if real is None:
            return False
        targets.append(real)
    for path in targets:
        try:
            os.unlink(path)
        except FileNotFoundError:
            pass
        except OSError:
            return False
    return True


def add_autostart(launcher: "desktop_files.Launcher", home: Path) -> None:
    if not _fake():
        desktop_files.add_autostart(launcher, home / ".config" / "autostart")


def remove_autostart(item: AutostartItem, home: Path) -> None:
    if not _fake():
        desktop_files.remove_autostart(item, home / ".config" / "autostart")
