"""Readers for systemd units: `systemctl show`, `list-unit-files` and the cgroup memory files. Pure parsers plus thin
readers that take a runner or a path, so tests need no real system."""

from __future__ import annotations

import os
import re
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from . import detect
from .detect import Runner

UNIT_RE = re.compile(r"^[A-Za-z0-9:_.@\\][A-Za-z0-9:_.@\\-]{0,199}\.(service|timer)$")
# The names a person may act on (the root helper and the user-session actions check with this). No "/", space, glob
# character or leading "-"; the backslash is systemd's own escape (dev-disk-by\x2duuid).
ACTION_UNIT_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9:_.@\\-]*\.(service|timer)$")
MAX_ACTION_UNIT = 256
SHOW_PROPERTIES = ("Id", "Description", "LoadState", "ActiveState", "SubState", "UnitFileState", "FragmentPath",
                   "Result", "ActiveEnterTimestamp")
UNIT_DIRS = {"system": ("/etc/systemd/system", "/usr/lib/systemd/system", "/lib/systemd/system"),
             "user": ("/etc/systemd/user", "/usr/lib/systemd/user")}
USER_SLICES = ("app.slice", "session.slice", "background.slice")
RUNNING_STATES = ("active", "activating", "reloading", "failed")
ENABLED_STATES = ("enabled", "enabled-runtime")
CGROUP_ROOT = Path("/sys/fs/cgroup")


@dataclass(frozen=True)
class Unit:
    name: str
    scope: str
    description: str
    load: str
    active: str
    sub: str
    file_state: str
    fragment: str
    result: str
    since: datetime | None


def is_valid_unit_name(name: str) -> bool:
    return bool(UNIT_RE.fullmatch(name)) and "/" not in name and ".." not in name


def parse_timestamp(text: str) -> datetime | None:
    """The `YYYY-MM-DD HH:MM:SS` part of a systemd timestamp as a naive local time."""

    match = re.search(r"\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}", text or "")
    if not match:
        return None
    try:
        return datetime.strptime(match.group(), "%Y-%m-%d %H:%M:%S")
    except ValueError:
        return None


def parse_show(output: str, scope: str) -> list[Unit]:
    found: list[Unit] = []
    for block in re.split(r"\n\s*\n", output):
        props: dict[str, str] = {}
        for line in block.splitlines():
            key, sep, value = line.partition("=")
            if sep:
                props[key] = value
        if not props.get("Id"):
            continue
        found.append(Unit(props["Id"], scope, props.get("Description", ""), props.get("LoadState", ""),
                          props.get("ActiveState", ""), props.get("SubState", ""), props.get("UnitFileState", ""),
                          props.get("FragmentPath", ""), props.get("Result", ""),
                          parse_timestamp(props.get("ActiveEnterTimestamp", ""))))
    return found


def parse_unit_files(output: str) -> dict[str, str]:
    states: dict[str, str] = {}
    for line in output.splitlines():
        parts = line.split()
        if len(parts) >= 2:
            states[parts[0]] = parts[1]
    return states


def _systemctl(scope: str, *args: str) -> list[str]:
    return ["systemctl", *(["--user"] if scope == "user" else []), *args, "--no-pager"]


def show_units(scope: str, run: Runner = detect._run) -> list[Unit]:
    """The loaded units, from `systemctl show`."""

    return parse_show(run(_systemctl(scope, "show", "*.service", "*.timer", "-p", ",".join(SHOW_PROPERTIES))), scope)


def unit_file_states(scope: str, run: Runner = detect._run) -> dict[str, str]:
    """Enablement state of every installed unit file, from `systemctl list-unit-files`."""

    return parse_unit_files(run(_systemctl(scope, "list-unit-files", "--type=service,timer", "--no-legend")))


def merge_units(scope: str, shown: list[Unit], files: dict[str, str], root: Path = Path("/")) -> list[Unit]:
    """The loaded units plus installed ones systemd has not loaded (`load="not-loaded"`). `root` is where the unit
    directories are looked up."""

    merged = list(shown)
    seen = {u.name for u in shown}
    for name, state in files.items():
        if (name in seen or name.endswith(("@.service", "@.timer")) or state == "alias"
                or not is_valid_unit_name(name)):
            continue
        fragment = next((str(path) for d in UNIT_DIRS[scope]
                         if (path := root / d.lstrip("/") / name).exists()), "")
        merged.append(Unit(name, scope, "", "not-loaded", "inactive", "dead", state, fragment, "", None))
    return merged


def read_units(scope: str, run: Runner = detect._run, root: Path = Path("/")) -> list[Unit]:
    return merge_units(scope, show_units(scope, run), unit_file_states(scope, run), root)


def unit_file_paths(root: Path = Path("/")) -> list[str]:
    """Every service and timer file in the unit directories of both scopes, as real paths (without `root`)."""

    found: list[str] = []
    for directories in UNIT_DIRS.values():
        for directory in directories:
            try:
                names = sorted(os.listdir(root / directory.lstrip("/")))
            except OSError:
                continue
            found += [f"{directory}/{n}" for n in names if n.endswith((".service", ".timer"))]
    return found


def visible_by_default(unit: Unit) -> bool:
    return unit.active in RUNNING_STATES or unit.file_state in ENABLED_STATES


def _read_int(path: Path) -> int | None:
    try:
        return int(path.read_text().strip())
    except (OSError, ValueError):
        return None


def _cgroup_dir(unit: Unit, cgroup_root: Path, uid: int) -> Path | None:
    if unit.scope != "user":
        return cgroup_root / "system.slice" / unit.name
    base = cgroup_root / "user.slice" / f"user-{uid}.slice" / f"user@{uid}.service"
    return next((p for s in USER_SLICES if (p := base / s / unit.name).is_dir()), None)


def service_memory(unit: Unit, cgroup_root: Path = CGROUP_ROOT, uid: int | None = None) -> int | None:
    """Memory a service uses, in bytes, without the page cache. None when it has no readable cgroup."""

    if not unit.name.endswith(".service") or not is_valid_unit_name(unit.name):
        return None
    directory = _cgroup_dir(unit, cgroup_root, os.getuid() if uid is None else uid)
    if directory is None:
        return None
    current = _read_int(directory / "memory.current")
    try:
        stat = (directory / "memory.stat").read_text()
    except OSError:
        return None
    file_line = next((line.split() for line in stat.splitlines() if line.startswith("file ")), None)
    if current is None or not file_line or len(file_line) != 2 or not file_line[1].isdigit():
        return None
    return max(0, current - int(file_line[1]))
