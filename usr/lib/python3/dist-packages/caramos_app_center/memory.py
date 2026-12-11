"""RAM each Installed entry uses now: user processes by PSS, system services by their cgroup. Computed when the page
opens or on Refresh, never continuously. Pure assignment logic plus thin /proc readers that take a path."""

from __future__ import annotations

import os
import re
from dataclasses import dataclass
from pathlib import Path

from . import units as units_mod
from .model import Entry
from .units import Unit

INTERPRETER_RE = re.compile(r"^(python3.*|perl.*|bash|sh|dash|gjs|cjs|node|ruby.*)$")
ESCAPE_RE = re.compile(r"\\x([0-9a-fA-F]{2})")
DELETED_SUFFIX = " (deleted)"


@dataclass(frozen=True)
class Proc:
    pid: int
    ppid: int
    uid: int
    exe: str
    cgroup: str
    appimage: str
    pss: int | None


def parse_pss(text: str) -> int | None:
    """Bytes from the `Pss:` line of smaps_rollup, None when there is none."""

    for line in text.splitlines():
        if line.startswith("Pss:"):
            parts = line.split()
            if len(parts) >= 2 and parts[1].isdigit():
                return int(parts[1]) * 1024
    return None


def _read(path: Path) -> str | None:
    try:
        return path.read_text(errors="replace")
    except OSError:
        return None


def _parse_ppid(stat: str) -> int | None:
    # The command name may hold spaces and parentheses: fields start after the last ")".
    fields = stat[stat.rfind(")") + 1:].split()
    return int(fields[1]) if len(fields) > 1 and fields[1].isdigit() else None


def _parse_uid(status: str) -> int | None:
    for line in status.splitlines():
        if line.startswith("Uid:"):
            parts = line.split()
            return int(parts[1]) if len(parts) > 1 and parts[1].isdigit() else None
    return None


# Where a program that renamed its process (setproctitle) is looked for by that name.
COMMAND_DIRS = (Path("/usr/bin"), Path("/usr/local/bin"))
# Where the module of `python3 -m <module>` is looked for.
MODULE_DIRS = (Path("/usr/lib/python3/dist-packages"),)
_MODULE_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*(\.[A-Za-z_][A-Za-z0-9_]*)*$")


def _module_path(module: str, module_dirs: tuple[Path, ...]) -> str | None:
    if not _MODULE_RE.match(module):
        return None
    relative = Path(*module.split("."))
    for directory in module_dirs:
        for path in (directory / relative.with_suffix(".py"), directory / relative / "__main__.py",
                     directory / relative / "__init__.py"):
            if path.is_file():
                return str(path)
    return None


def _script_path(exe: str, cmdline: str, command_dirs: tuple[Path, ...] = COMMAND_DIRS,
                 module_dirs: tuple[Path, ...] = MODULE_DIRS) -> str:
    """The script an interpreter runs, so a Python tool is not counted as python3.

    `python3 -m <module>` counts as the file of the module (the App Center's own scan, `python3 -m
    caramos_app_center.inventory`, is the App Center). A program that renames its process (setproctitle: Mint's
    Update Manager shows as "mintUpdate", its arguments blanked) leaves no script path; its new name is then looked
    for as a command (/usr/bin/mintupdate), so it is counted as its app rather than as "Python (v3.12)"."""

    if not INTERPRETER_RE.match(os.path.basename(exe)):
        return exe
    args = cmdline.split("\0")
    for index, arg in enumerate(args[1:], start=1):
        if arg == "-m" and index + 1 < len(args):
            return _module_path(args[index + 1], module_dirs) or exe
        if arg.startswith("/") and os.path.isfile(arg):
            return arg
    name = args[0].strip() if args else ""
    if name and "/" not in name and not INTERPRETER_RE.match(name):
        for directory in command_dirs:
            for candidate in dict.fromkeys((name, name.lower())):
                path = directory / candidate
                if path.is_file():
                    return str(path)
    return exe


def _read_process(directory: Path, uid: int) -> Proc | None:
    stat, status = _read(directory / "stat"), _read(directory / "status")
    if stat is None or status is None:
        return None
    ppid, owner = _parse_ppid(stat), _parse_uid(status)
    if ppid is None or owner is None:
        return None
    cmdline = _read(directory / "cmdline") or ""
    try:
        exe = os.readlink(directory / "exe")
    except OSError:
        exe = ""
    if exe.endswith(DELETED_SUFFIX):
        exe = exe[:-len(DELETED_SUFFIX)]
    if not exe and not cmdline:
        return None  # kernel thread, or gone
    exe = _script_path(exe, cmdline) if exe else exe
    cgroup_line = next((line for line in (_read(directory / "cgroup") or "").splitlines()
                        if line.startswith("0::")), "")
    pss, appimage = None, ""
    if owner == uid:
        smaps = _read(directory / "smaps_rollup")
        pss = parse_pss(smaps) if smaps is not None else None
        for item in (_read(directory / "environ") or "").split("\0"):
            if item.startswith("APPIMAGE="):
                appimage = item[len("APPIMAGE="):]
    return Proc(pid=int(directory.name), ppid=ppid, uid=owner, exe=exe, cgroup=cgroup_line[3:], appimage=appimage,
                pss=pss)


def read_processes(proc: Path = Path("/proc"), uid: int | None = None) -> list[Proc]:
    """Every readable process; PSS and APPIMAGE only for the user's own. Vanished processes are skipped."""

    uid = os.getuid() if uid is None else uid
    try:
        names = sorted((n for n in os.listdir(proc) if n.isdigit()), key=int)
    except OSError:
        return []
    found = (_read_process(proc / name, uid) for name in names)
    return [p for p in found if p is not None]


def _unescape(name: str) -> str:
    return ESCAPE_RE.sub(lambda m: chr(int(m.group(1), 16)), name)


def _scope_candidates(leaf: str) -> tuple[str, list[str]]:
    """For `app[-<launcher>]-<ApplicationID>-<RANDOM>.scope`: (flatpak id or "", desktop id candidates)."""

    if not (leaf.startswith("app-") and leaf.endswith(".scope")):
        return "", []
    core = leaf[len("app-"):-len(".scope")].rpartition("-")[0]
    if core.startswith("flatpak-"):
        return core[len("flatpak-"):], []
    candidates = [core]
    if "-" in core:
        candidates.append(core.partition("-")[2])
    return "", candidates


def assign_memory(procs: list[Proc], entries: list[Entry], exe_owner: dict[str, str]) -> dict[str, int]:
    """Bytes per entry id. A process goes to the first rule that matches: its service unit (not counted here, see
    service_ram), its Flatpak or launcher scope, its AppImage, the package owning its exe, then its nearest assigned
    ancestor."""

    by_flatpak = {e.flatpak_id: e.id for e in reversed(entries) if e.flatpak_id}
    by_launcher = {launcher.removesuffix(".desktop"): e.id for e in reversed(entries) for launcher in e.launchers}
    by_appimage = {e.appimage: e.id for e in reversed(entries) if e.appimage}
    by_package = {key: e.id for e in reversed(entries) for pkg in e.packages for key in (pkg, pkg.split(":")[0])}
    by_unit = {name: e.id for e in reversed(entries) for name in e.units}
    by_pid = {p.pid: p for p in procs}

    def direct(p: Proc) -> tuple[str | None, bool]:
        leaf = _unescape(p.cgroup.rstrip("/").rpartition("/")[2])
        if leaf in by_unit:
            return by_unit[leaf], False
        flatpak_id, candidates = _scope_candidates(leaf)
        if flatpak_id in by_flatpak:
            return by_flatpak[flatpak_id], True
        for candidate in candidates:
            if candidate in by_launcher:
                return by_launcher[candidate], True
        if p.appimage in by_appimage:
            return by_appimage[p.appimage], True
        owner = exe_owner.get(p.exe)
        if owner is not None and owner in by_package:
            return by_package[owner], True
        return None, True

    resolved: dict[int, tuple[str | None, bool]] = {}

    def resolve(p: Proc) -> tuple[str | None, bool]:
        if p.pid in resolved:
            return resolved[p.pid]
        resolved[p.pid] = (None, True)  # guards a parent cycle
        result = direct(p)
        parent = by_pid.get(p.ppid)
        if result[0] is None and parent is not None:
            result = (resolve(parent)[0], True)
        resolved[p.pid] = result
        return result

    totals: dict[str, int] = {}
    for p in procs:
        entry_id, counted = resolve(p)
        if entry_id is not None and counted and p.pss is not None:
            totals[entry_id] = totals.get(entry_id, 0) + p.pss
    return totals


def service_ram(entries: list[Entry], units: list[Unit], cgroup_root: Path = units_mod.CGROUP_ROOT) -> dict[str, int]:
    """Bytes per entry id from the cgroups of its units, page cache excluded; each (scope, name) counted once."""

    measured: dict[tuple[str, str], int | None] = {}
    totals: dict[str, int] = {}
    for entry in entries:
        seen: set[tuple[str, str]] = set()
        for unit in units:
            key = (unit.scope, unit.name)
            if unit.name not in entry.units or key in seen:
                continue
            seen.add(key)
            if key not in measured:
                measured[key] = units_mod.service_memory(unit, cgroup_root)
            if measured[key] is not None:
                totals[entry.id] = totals.get(entry.id, 0) + measured[key]
    return totals


def ram_by_entry(entries: list[Entry], units: list[Unit], procs: list[Proc], exe_owner: dict[str, str],
                 cgroup_root: Path = units_mod.CGROUP_ROOT) -> dict[str, int]:
    """Running entries only: PSS of their processes plus the memory of their services."""

    totals = assign_memory(procs, entries, exe_owner)
    for entry_id, size in service_ram(entries, units, cgroup_root).items():
        totals[entry_id] = totals.get(entry_id, 0) + size
    return totals
