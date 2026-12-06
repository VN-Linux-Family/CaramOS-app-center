"""Readers for Flatpak: installed apps and runtimes, pending updates and history. Pure parsers plus thin readers
that take a runner, so tests need no real system."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta
from decimal import Decimal, InvalidOperation

from . import detect
from .detect import Runner

LIST_COLUMNS = "application,name,version,branch,installation,origin,size"
HISTORY_COLUMNS = "time,change,application,branch,installation"
# Flatpak formats numbers and dates by locale; a Vietnamese session would print "1,1 GB" and Vietnamese months.
FLATPAK = ["env", "-u", "LC_ALL", "LC_NUMERIC=C", "LC_TIME=C", "flatpak"]
UNITS = {"byte": 1, "bytes": 1, "kB": 10**3, "MB": 10**6, "GB": 10**9, "TB": 10**12}
MONTHS = {m: i for i, m in enumerate(("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov",
                                      "Dec"), 1)}


@dataclass(frozen=True)
class FlatpakRef:
    app_id: str
    name: str
    version: str
    branch: str
    installation: str
    origin: str
    size_bytes: int
    kind: str


@dataclass(frozen=True)
class FlatpakEvent:
    time: datetime
    change: str
    app_id: str
    branch: str
    installation: str


def parse_size(text: str) -> int:
    parts = text.replace(" ", " ").split()
    if len(parts) != 2 or parts[1] not in UNITS:
        return 0
    try:
        return int(Decimal(parts[0].replace(",", ".")) * UNITS[parts[1]])
    except (InvalidOperation, ValueError, OverflowError):
        return 0


def parse_list(output: str, kind: str) -> list[FlatpakRef]:
    refs: list[FlatpakRef] = []
    for line in output.splitlines():
        cells = line.split("\t")
        if len(cells) < 7 or not cells[0].strip():
            continue
        app_id, name, version, branch, installation, origin, size = (c.strip() for c in cells[:7])
        refs.append(FlatpakRef(app_id, name, version, branch, installation, origin, parse_size(size), kind))
    return refs


def read_flatpaks(run: Runner = detect._run) -> list[FlatpakRef]:
    refs: list[FlatpakRef] = []
    for kind in ("app", "runtime"):
        refs += parse_list(run([*FLATPAK, "list", f"--{kind}", f"--columns={LIST_COLUMNS}"]), kind)
    return refs


def parse_updates(output: str) -> dict[str, str]:
    updates: dict[str, str] = {}
    for line in output.splitlines():
        app_id, _, version = line.partition("\t")
        if app_id.strip():
            updates[app_id.strip()] = version.strip()
    return updates


def read_updates(run: Runner = detect._run) -> dict[tuple[str, str], str]:
    updates: dict[tuple[str, str], str] = {}
    for installation in ("system", "user"):
        output = run([*FLATPAK, "remote-ls", "--updates", "--app", "--columns=application,version",
                      f"--{installation}"])
        updates |= {(installation, app_id): version for app_id, version in parse_updates(output).items()}
    return updates


def _parse_time(text: str, now: datetime) -> datetime | None:
    """`Dec  5 15:00:55` has no year: take now's year, or the one before when that lands in the future."""

    parts = text.split()
    if len(parts) != 3 or parts[0] not in MONTHS or not parts[1].isdigit():
        return None
    try:
        moment = datetime.strptime(parts[2], "%H:%M:%S")
        found = datetime(now.year, MONTHS[parts[0]], int(parts[1]), moment.hour, moment.minute, moment.second)
        if found > now + timedelta(days=1):
            found = found.replace(year=now.year - 1)
    except ValueError:
        return None
    return found


def parse_history(output: str, now: datetime | None = None) -> list[FlatpakEvent]:
    now = now or datetime.now()
    events: list[FlatpakEvent] = []
    for line in output.replace(" ", " ").replace(" ", " ").splitlines():
        cells = line.split("\t")
        if len(cells) < 5:
            continue
        when = _parse_time(cells[0], now)
        if when is None:
            continue
        events.append(FlatpakEvent(when, cells[1].strip(), cells[2].strip(), cells[3].strip(), cells[4].strip()))
    return events


def read_history(run: Runner = detect._run) -> list[FlatpakEvent]:
    return parse_history(run([*FLATPAK, "history", f"--columns={HISTORY_COLUMNS}"]))
