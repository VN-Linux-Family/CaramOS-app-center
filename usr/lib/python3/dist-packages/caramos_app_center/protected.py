"""What the window and the root helper never remove, stop or switch off, and the removal planner.

Both sides import this module: the window plans a removal as the user, the helper simulates again as root and refuses
any locked package or any difference. Everything fails closed: an empty or broken simulation is an error."""

from __future__ import annotations

import json
import os
import re
import subprocess
from collections.abc import Iterable
from dataclasses import dataclass
from fnmatch import fnmatchcase
from pathlib import Path

from . import detect, pkgdb
from .catalog import DATA_DIR
from .detect import Runner
from .pkgdb import Package

PROTECTED_FILE = DATA_DIR / "protected.json"
REASONS = frozenset({"essential", "core", "kernel", "driver", "session", "caramos", "service", "autostart",
                     "kernel-updates"})
WARNINGS = frozenset({"firewall", "veyon", "printing", "bluetooth", "modem", "discovery", "memory", "keyring",
                      "screen-lock"})
# AutomaticRemove=false: a plain `remove` never takes the orphans that were there before (spec 7.7), whatever apt.conf
# says; `autoremove` and `remove --autoremove` still do, as the plan asks them.
APT_SIM = ["apt-get", "-s", "-o", "Debug::NoLocking=1", "-o", "APT::Get::AutomaticRemove=false"]
# The window runs three simulations in a row before a removal dialog; each can take a while on a hard disk.
SIM_TIMEOUT = 120
# The desktops of protected.json's "session". pkexec gives the helper no desktop session to ask which one runs, so the
# session packages of every desktop stay locked (fail closed); the window and the scan lock them too (lock_context).
SESSION_DESKTOPS = ("X-Cinnamon", "XFCE")
_KERNEL = re.compile(r"-(\d+\.\d+\.\d+-\d+(?:-[A-Za-z][\w-]*)?)$")
_KERNEL_BASE = re.compile(r"\d+\.\d+\.\d+-\d+")
_REMV = re.compile(r"^Remv (\S+)", re.MULTILINE)


class ProtectedError(Exception):
    """protected.json is missing or malformed."""


@dataclass(frozen=True)
class Lock:
    reason: str


@dataclass(frozen=True)
class LockContext:
    running_kernel: str
    newest_kernel: str
    session_metas: tuple[str, ...]


def kernel_version_of(name: str) -> str:
    """`6.14.0-37-generic` for `linux-image-6.14.0-37-generic`; headers without a flavor give `6.14.0-37`."""

    match = _KERNEL.search(name) if name.startswith("linux-") else None
    return match.group(1) if match else ""


def _numbers(version: str) -> tuple[int, ...]:
    return tuple(int(n) for n in re.findall(r"\d+", _KERNEL_BASE.match(version).group(0)))  # type: ignore[union-attr]


def newest_kernel(packages: dict[str, Package]) -> str:
    versions = [kernel_version_of(p.name) for p in packages.values() if p.name.startswith("linux-image-")]
    versions = [v for v in versions if v]
    return max(versions, key=lambda v: (_numbers(v), v)) if versions else ""


def _kernel_locked(name: str, ctx: LockContext) -> bool:
    version = kernel_version_of(name)
    if not version:
        return False
    targets = {v for v in (ctx.running_kernel, ctx.newest_kernel) if v}
    bases = {m.group(0) for v in targets if (m := _KERNEL_BASE.match(v))}
    flavorless = _KERNEL_BASE.fullmatch(version) is not None
    return version in targets or (flavorless and version in bases)


class Protected:
    def __init__(self, data: dict) -> None:
        self._data = data

    def _lookup(self, name: str, exact: str, patterns: str) -> Lock | None:
        reason = self._data[exact].get(name)
        if reason is None:
            reason = next((r for p, r in self._data[patterns].items() if fnmatchcase(name, p)), None)
        return Lock(reason) if reason else None

    def package_lock(self, pkg: Package, ctx: LockContext) -> Lock | None:
        if pkg.essential or pkg.priority == "required":
            return Lock("essential")
        found = self._lookup(pkg.name, "packages", "package_patterns")
        if found:
            return found
        if _kernel_locked(pkg.name, ctx):
            return Lock("kernel")
        if pkg.name in ctx.session_metas:
            return Lock("session")
        return None

    def service_lock(self, unit: str) -> Lock | None:
        return self._lookup(unit, "services", "service_patterns")

    def autostart_lock(self, file_name: str) -> Lock | None:
        return self._lookup(file_name, "autostart", "autostart_patterns")

    def update_center(self, name: str) -> bool:
        return name in self._data["update_center"]

    def no_upgrade(self, name: str) -> bool:
        return self.update_center(name) or any(fnmatchcase(name, p) for p in self._data["no_upgrade_patterns"])

    def warning(self, name: str) -> str:
        return self._data["warn"].get(name, "")

    def warnings(self, names: Iterable[str]) -> tuple[str, ...]:
        """The warning kinds of these packages, in their order, each once."""

        return tuple(dict.fromkeys(kind for name in names if (kind := self.warning(name))))

    def session_metas(self, desktop_names: list[str]) -> tuple[str, ...]:
        metas: list[str] = []
        for desktop in desktop_names:
            for name in self._data["session"].get(desktop, []):
                if name not in metas:
                    metas.append(name)
        return tuple(metas)


_DICT_KEYS = ("packages", "package_patterns", "services", "service_patterns", "autostart", "autostart_patterns")
_LIST_KEYS = ("no_upgrade_patterns", "update_center")


def _validate(data: object) -> dict:
    if not isinstance(data, dict) or data.get("schema") != 1:
        raise ProtectedError("not a schema 1 protected list")
    for key in _DICT_KEYS:
        table = data.get(key)
        if not isinstance(table, dict) or not all(isinstance(k, str) and v in REASONS for k, v in table.items()):
            raise ProtectedError(f"bad {key}")
    for key in _LIST_KEYS:
        if not isinstance(data.get(key), list) or not all(isinstance(v, str) for v in data[key]):
            raise ProtectedError(f"bad {key}")
    session = data.get("session")
    if (not isinstance(session, dict) or not all(
            isinstance(v, list) and all(isinstance(n, str) for n in v) for v in session.values())):
        raise ProtectedError("bad session")
    warn = data.get("warn")
    if not isinstance(warn, dict) or not all(v in WARNINGS for v in warn.values()):
        raise ProtectedError("bad warn")
    return data


def load_protected(path: Path = PROTECTED_FILE) -> Protected:
    try:
        return Protected(_validate(json.loads(path.read_text(encoding="utf-8"))))
    except (OSError, ValueError) as error:
        raise ProtectedError(f"cannot read {path}: {error}") from error


def lock_context(packages: dict[str, Package], protected: Protected, running_kernel: str) -> LockContext:
    """The LockContext of every lock check: the running and the newest kernel, and the session packages of every
    desktop. The helper checks with it, and so do the window's removal plan and the scan's lock marks, so a lock never
    shows only after the password."""

    return LockContext(running_kernel, newest_kernel(packages), protected.session_metas(list(SESSION_DESKTOPS)))


@dataclass(frozen=True)
class RemovalPlan:
    requested: tuple[str, ...]
    removed: tuple[str, ...]
    orphans: tuple[str, ...]
    locked: tuple[tuple[str, str], ...]
    error: str
    blockers: tuple[str, ...] = ()   # apt's own dependency lines when error is "needed" (for Details)
    warnings: tuple[str, ...] = ()   # the warning kinds (protected.json "warn") of what the removal takes

    @property
    def ok(self) -> bool:
        return not self.error

    @property
    def all_packages(self) -> tuple[str, ...]:
        return tuple(sorted(set(self.removed) | set(self.orphans)))


def _bare(name: str) -> str:
    base, _, arch = name.rpartition(":")
    return base if base and arch in pkgdb.NATIVE_ARCHES else name


def parse_removals(output: str) -> set[str]:
    return {_bare(name) for name in _REMV.findall(output)}


def _has_error(output: str) -> bool:
    return any(line.startswith("E:") for line in output.splitlines())


def _locks(names, packages: dict[str, Package], protected: Protected, ctx: LockContext) -> tuple[tuple[str, str], ...]:
    found = []
    for name in sorted(names):
        lock = protected.package_lock(packages[name], ctx)
        if lock:
            found.append((name, lock.reason))
    return tuple(found)


_UNMET = "The following packages have unmet dependencies:"
_MAX_BLOCKERS = 8


def _unresolvable(output: str) -> bool:
    """True when apt's resolver found no way to remove the request (not a lock, not an empty run)."""

    for line in output.splitlines():
        if line.strip() == _UNMET:
            return True
        if line.startswith("E:") and ("pkgProblemResolver" in line or "Unable to correct problems" in line):
            return True
    return False


def _blockers(output: str) -> tuple[str, ...]:
    """The indented lines after the "unmet dependencies" line, stripped, at most _MAX_BLOCKERS."""

    lines: list[str] = []
    seen = False
    for line in output.splitlines():
        if line.strip() == _UNMET:
            seen = True
        elif seen and line[:1] in (" ", "\t") and line.strip():
            lines.append(line.strip())
        elif seen:
            break
    return tuple(lines[:_MAX_BLOCKERS])


def _failed(output: str) -> bool:
    """Empty stdout can only be a failed apt-get (a good run prints "Reading package lists...")."""

    return not output.strip() or _has_error(output)


def apt_sim_run(args: list[str]) -> str:
    """The window's runner for the removal simulation: stdout and stderr when apt exits 0 or 100 (100 is "no way to
    remove it": its dependency lines go to stdout, its `E:` lines to stderr), "" for any other exit code, a missing
    program or a timeout (SIM_TIMEOUT). apt answers in English whatever the session's language (LC_ALL), because the
    plan reads its words. The helper keeps detect._run, so it still fails closed."""

    env = {**os.environ, "LC_ALL": "C.UTF-8"}
    try:
        done = subprocess.run(args, check=False, capture_output=True, text=True, timeout=SIM_TIMEOUT, env=env)
    except (OSError, subprocess.TimeoutExpired):
        return ""
    return done.stdout + done.stderr if done.returncode in (0, 100) else ""


def plan_removal(requested: list[str], packages: dict[str, Package], protected: Protected, ctx: LockContext,
                 run: Runner = detect._run) -> RemovalPlan:
    wanted = tuple(requested)

    def refuse(error: str) -> RemovalPlan:
        return RemovalPlan(wanted, (), (), (), error)

    if not wanted:
        return refuse("simulation-failed")
    plain = run([*APT_SIM, "remove", "--", *wanted])
    auto = run([*APT_SIM, "autoremove"])
    both = run([*APT_SIM, "remove", "--autoremove", "--", *wanted])
    if any("fix-broken" in out for out in (plain, auto, both)):
        return refuse("simulation-failed")   # packages that were broken before this removal
    if _failed(plain) or _failed(both):
        # Only a computer whose request-free autoremove runs clean can blame the request itself.
        stuck = next((out for out in (plain, both) if _failed(out) and _unresolvable(out)), None)
        if stuck is None or _failed(auto):
            return refuse("simulation-failed")
        return RemovalPlan(wanted, (), (), (), "needed", _blockers(stuck))
    if _failed(auto):
        return refuse("simulation-failed")
    removed, existing, with_orphans = parse_removals(plain), parse_removals(auto), parse_removals(both)
    if not set(wanted) <= removed or not removed <= with_orphans:
        return refuse("simulation-failed")
    orphans = with_orphans - removed - existing
    if any(name not in packages for name in removed | orphans):
        return refuse("changed")
    locked = _locks(removed | orphans, packages, protected, ctx)
    going = sorted(removed | orphans)
    return RemovalPlan(wanted, tuple(sorted(removed)), tuple(sorted(orphans)), locked, "locked" if locked else "",
                       warnings=protected.warnings(going))


def check_helper_removal(args: list[str], packages: dict[str, Package], protected: Protected, ctx: LockContext,
                         run: Runner = detect._run) -> str:
    """The helper's last check before it removes exactly `args`: "", "locked", "changed" or "simulation-failed"."""

    if not args:
        return "simulation-failed"
    output = run([*APT_SIM, "remove", "--", *args])
    removed = parse_removals(output)
    if _failed(output) or not set(args) <= removed:
        return "simulation-failed"
    if any(name not in packages for name in removed):
        return "changed"
    if _locks(removed, packages, protected, ctx):
        return "locked"
    return "" if removed == set(args) else "changed"
