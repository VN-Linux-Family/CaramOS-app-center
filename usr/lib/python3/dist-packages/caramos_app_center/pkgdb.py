"""Readers for the package database: dpkg status, apt's extended states, the fresh-install baseline, apt history and
file owners. Pure parsers plus thin readers that take a runner or a path, so tests need no real system."""

from __future__ import annotations

import gzip
import re
import subprocess
import zlib
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from . import detect
from .detect import Runner

DPKG_FORMAT = ("${Package}\t${source:Package}\t${Version}\t${Architecture}\t${Installed-Size}\t${Essential}\t"
               "${Priority}\t${Section}\t${db:Status-Status}\t${binary:Summary}\n")
BASELINE = Path("/var/log/installer/initial-status.gz")
NATIVE_ARCHES = ("amd64", "all")
GZIP_MAGIC = b"\x1f\x8b"
OWNER_CHUNK = 500
PROGRAM_DIRS = ("/usr/bin/", "/usr/sbin/", "/bin/", "/sbin/")


@dataclass(frozen=True)
class Package:
    name: str
    source: str
    version: str
    arch: str
    installed_kib: int
    essential: bool
    priority: str
    section: str
    summary: str


def parse_packages(output: str) -> dict[str, Package]:
    """Installed packages by name. A copy of another architecture is keyed `name:arch`."""

    packages: dict[str, Package] = {}
    for line in output.splitlines():
        parts = line.split("\t")
        if len(parts) < 10 or parts[8] != "installed":
            continue
        name, source, version, arch, size, essential, priority, section, _, summary = parts[:10]
        try:
            kib = int(size or 0)
        except ValueError:
            kib = 0
        key = name if arch in NATIVE_ARCHES else f"{name}:{arch}"
        packages[key] = Package(name, source or name, version, arch, kib, essential == "yes", priority, section,
                                summary)
    return packages


def read_packages(run: Runner = detect._run) -> dict[str, Package]:
    return parse_packages(run(["dpkg-query", "-W", f"-f={DPKG_FORMAT}"]))


def _stanzas(text: str) -> list[dict[str, str]]:
    stanzas: list[dict[str, str]] = []
    for block in re.split(r"\n\s*\n", text):
        fields: dict[str, str] = {}
        for line in block.splitlines():
            key, sep, value = line.partition(":")
            if sep and not line[:1].isspace():
                fields[key] = value.strip()
        if fields:
            stanzas.append(fields)
    return stanzas


def _stanza_key(stanza: dict[str, str]) -> str:
    """The package key of a stanza, as parse_packages makes it: `name:arch` for another architecture's copy. A stanza
    without an Architecture line keeps the bare name."""

    arch = stanza.get("Architecture", "")
    return stanza["Package"] if not arch or arch in NATIVE_ARCHES else f"{stanza['Package']}:{arch}"


def parse_extended_states(text: str) -> set[str]:
    """Packages apt marked as automatically installed, keyed as parse_packages keys them."""

    return {_stanza_key(s) for s in _stanzas(text) if "Package" in s and s.get("Auto-Installed") == "1"}


def _read_text(path: Path) -> str:
    """Text of a plain or gzip file (told apart by the magic bytes). Raises OSError, EOFError on bad data."""

    data = path.read_bytes()
    if data[:2] == GZIP_MAGIC:
        try:
            data = gzip.decompress(data)
        except zlib.error as error:
            raise OSError(f"damaged gzip data in {path}") from error
    return data.decode("utf-8", errors="replace")


def read_baseline(path: Path = BASELINE) -> set[str] | None:
    """Packages installed when the system was installed, keyed as parse_packages keys them; None when the file is
    missing or unreadable."""

    try:
        text = _read_text(path)
    except (OSError, EOFError):
        return None
    names: set[str] = set()
    for stanza in _stanzas(text):
        status = stanza.get("Status", "").split()
        if "Package" in stanza and len(status) >= 3 and status[2] == "installed":
            names.add(_stanza_key(stanza))
    return names


@dataclass(frozen=True)
class AptEvent:
    start: datetime
    commandline: str
    requested_by: str
    installed: tuple[tuple[str, str, bool], ...]
    upgraded: tuple[tuple[str, str, str], ...]
    removed: tuple[str, ...]


_HISTORY_ITEM = re.compile(r"([^\s,()]+):(\S+) \(([^)]*)\)")


def _history_items(line: str) -> list[tuple[str, list[str]]]:
    items = []
    for match in _HISTORY_ITEM.finditer(line):
        name, arch = match.group(1), match.group(2)
        items.append((name if arch in NATIVE_ARCHES else f"{name}:{arch}", match.group(3).split(", ")))
    return items


def parse_apt_history(text: str) -> list[AptEvent]:
    events: list[AptEvent] = []
    for stanza in _stanzas(text):
        try:
            start = datetime.strptime(" ".join(stanza.get("Start-Date", "").split()), "%Y-%m-%d %H:%M:%S")
        except ValueError:
            continue
        installed = tuple((name, parts[0], parts[-1] == "automatic")
                          for name, parts in _history_items(stanza.get("Install", "")))
        upgraded = tuple((name, parts[0], parts[1] if len(parts) > 1 else "")
                         for name, parts in _history_items(stanza.get("Upgrade", "")))
        removed = tuple(name for key in ("Remove", "Purge") for name, _ in _history_items(stanza.get(key, "")))
        events.append(AptEvent(start, stanza.get("Commandline", ""), stanza.get("Requested-By", ""), installed,
                               upgraded, removed))
    return events


def _rotation(path: Path) -> int:
    match = re.fullmatch(r"history\.log\.(\d+)\.gz", path.name)
    return int(match.group(1)) if match else -1


def read_apt_history(log_dir: Path = Path("/var/log/apt")) -> list[AptEvent]:
    """All events, oldest first: history.log.N.gz from the highest N down, then history.log."""

    try:
        rotated = sorted((p for p in log_dir.glob("history.log.*.gz") if _rotation(p) >= 0), key=_rotation,
                         reverse=True)
    except OSError:
        return []
    events: list[AptEvent] = []
    for path in [*rotated, log_dir / "history.log"]:
        try:
            events.extend(parse_apt_history(_read_text(path)))
        except (OSError, EOFError):
            continue
    return events


def run_any(args: list[str]) -> str:
    """Stdout whatever the exit code (dpkg-query -S exits 1 when some paths have no owner but still prints the rest)."""

    try:
        return subprocess.run(args, check=False, capture_output=True, text=True,
                              timeout=detect.COMMAND_TIMEOUT).stdout
    except (OSError, subprocess.TimeoutExpired):
        return ""


def _bare(name: str) -> str:
    base, _, arch = name.rpartition(":")
    return base if base and arch in NATIVE_ARCHES else name


def parse_owners(output: str) -> dict[str, str]:
    """Path -> first owning package, from `dpkg-query -S` lines."""

    owned: dict[str, str] = {}
    for line in output.splitlines():
        if line.startswith(("diversion by ", "local diversion ")):
            continue
        match = re.fullmatch(r"(.+?): (/.*)", line)
        if match:
            owned[match.group(2)] = _bare(match.group(1).split(", ")[0])
    return owned


def owners(paths: Iterable[str], run: Runner = run_any) -> dict[str, str]:
    wanted = list(paths)
    owned: dict[str, str] = {}
    for i in range(0, len(wanted), OWNER_CHUNK):
        owned.update(parse_owners(run(["dpkg-query", "-S", "--", *wanted[i:i + OWNER_CHUNK]])))
    return owned


def package_files(name: str, arch: str, info_dir: Path = Path("/var/lib/dpkg/info")) -> list[str]:
    for candidate in (info_dir / f"{name}.list", info_dir / f"{name}:{arch}.list"):
        try:
            return [line for line in candidate.read_text(errors="replace").splitlines() if line]
        except OSError:
            continue
    return []


def program_files(files: Iterable[str]) -> list[str]:
    """Files directly under a program directory (no deeper directory)."""

    return [f for f in files if any(f.startswith(d) and f[len(d):] and "/" not in f[len(d):] for d in PROGRAM_DIRS)]
