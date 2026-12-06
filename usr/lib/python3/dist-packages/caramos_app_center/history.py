"""The recent-updates list: what changed on this computer in the last 30 days, grouped by day.

It reads apt's `Upgrade:` lines, Flatpak's update records and the App Center helper's own log (`history.jsonl`, one JSON
object per line, written by the root helper through `append_record`). It also shows what the computer updated by
itself, because apt's log has no author for those runs. Installs and removals are not updates. No GTK here."""

from __future__ import annotations

import json
import os
import re
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from pathlib import Path

from .flatpak_info import FlatpakEvent
from .model import Entry, Tab
from .pkgdb import AptEvent

HISTORY_FILE = Path("/var/log/caramos-app-center/history.jsonl")
# The helper's records that are updates. apt and Flatpak log their own (history.log's Upgrade: lines, flatpak
# history), so the helper's pkg-upgrade or flathub-update records would list each update twice; a recipe's update is
# in no other log. Installs are not updates.
UPDATE_ACTIONS = frozenset({"recipe-reinstall"})
_EPOCH = re.compile(r"^\d+:")


@dataclass(frozen=True)
class DayGroup:
    day: date
    items: list[str]  # "Firefox 133.0": the apps updated that day, newest first
    system_count: int  # packages updated that belong to no app


def display_version(version: str) -> str:
    """The upstream version a person recognises: no epoch, no Debian revision, nothing from a `+` or `~`.
    `1:133.0+linuxmint1-1` gives `133.0`."""

    upstream = _EPOCH.sub("", version).rsplit("-", 1)[0]
    return re.split(r"[+~]", upstream, maxsplit=1)[0]


def append_record(record: dict, path: Path = HISTORY_FILE) -> None:
    """Add one line. Directory 0755, file 0644; never follows a symlink at `path`. A line is written with one write
    call, and a file that ends in a half line (a crash) gets a line break first, so the new record stays readable."""

    try:
        path.parent.mkdir(mode=0o755, parents=True)
        path.parent.chmod(0o755)  # mkdir's mode is cut by the umask
    except FileExistsError:
        pass
    line = json.dumps(record, ensure_ascii=True, separators=(",", ":")).encode() + b"\n"
    fd = os.open(path, os.O_RDWR | os.O_APPEND | os.O_CREAT | os.O_NOFOLLOW | os.O_CLOEXEC, 0o644)
    try:
        os.fchmod(fd, 0o644)
        size = os.fstat(fd).st_size
        if size and os.pread(fd, 1, size - 1) != b"\n":
            line = b"\n" + line
        os.write(fd, line)
    finally:
        os.close(fd)


def read_records(path: Path = HISTORY_FILE) -> list[dict]:
    """The records, oldest first. A line that is not a JSON object is skipped; an unreadable file gives []."""

    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return []
    records = []
    for line in text.splitlines():
        try:
            found = json.loads(line)
        except ValueError:
            continue
        if isinstance(found, dict):
            records.append(found)
    return records


def group_to_dict(group: DayGroup) -> dict:
    return {"day": group.day.isoformat(), "items": list(group.items), "system_count": group.system_count}


def group_from_dict(data: dict) -> DayGroup:
    return DayGroup(date.fromisoformat(data["day"]), [str(i) for i in data["items"]], int(data["system_count"]))


def _local(moment: datetime) -> datetime:
    """The wall-clock time on this computer; apt and Flatpak write times without a zone."""

    return moment.astimezone().replace(tzinfo=None) if moment.tzinfo else moment


def _record_time(record: dict) -> datetime | None:
    try:
        return _local(datetime.fromisoformat(str(record["time"])))
    except (KeyError, ValueError):
        return None


def _record_updates(record: dict) -> list[str]:
    ok = record.get("ok") is True and record.get("action") in UPDATE_ACTIONS and isinstance(record.get("items"), list)
    return [str(item) for item in record["items"]] if ok else []


def _updates_in_time_order(entries: list[Entry], apt_events: list[AptEvent], flatpak_events: list[FlatpakEvent],
                           records: list[dict]) -> list[tuple[datetime, Entry | None, str, str]]:
    """Every update as (time, the entry of `entries` it belongs to or None, what it updated, new version), oldest
    first."""

    def owner(package: str) -> Entry | None:
        return next((e for e in entries if package in e.packages), None)

    def by_flatpak(app_id: str) -> Entry | None:
        return next((e for e in entries if e.flatpak_id == app_id), None)

    def by_item(item: str) -> Entry | None:
        return next((e for e in entries if item in (e.id, e.catalog_id)), None)

    found: list[tuple[datetime, Entry | None, str, str]] = []
    for event in apt_events:
        for name, _, new in event.upgraded:
            found.append((event.start, owner(name), name, new))
    for flatpak in flatpak_events:
        if flatpak.change.split()[-1:] == ["update"]:
            found.append((flatpak.time, by_flatpak(flatpak.app_id), flatpak.app_id, ""))
    for record in records:
        when = _record_time(record)
        for item in _record_updates(record) if when else []:
            found.append((when, by_item(item), item, ""))
    return sorted(found, key=lambda item: item[0])


def recent_updates(entries: list[Entry], apt_events: list[AptEvent], flatpak_events: list[FlatpakEvent],
                   records: list[dict], now: datetime, days: int = 30) -> list[DayGroup]:
    """Updates of the last `days` days, newest day first. An app updated more than once in a day shows once, with its
    newest version; the packages that belong to no app are only counted."""

    start = _local(now) - timedelta(days=days)
    shown: dict[date, dict[str, str]] = {}
    system: dict[date, set[str]] = {}
    yours = [e for e in entries if e.tab == Tab.YOURS]
    for when, owner, name, new in _updates_in_time_order(yours, apt_events, flatpak_events, records):
        if when < start:
            continue
        if owner is None:
            system.setdefault(when.date(), set()).add(name)
            continue
        text = f"{owner.name} {display_version(new)}".strip()
        items = shown.setdefault(when.date(), {})
        if new or owner.id not in items:  # a record without a version must not replace a version
            items.pop(owner.id, None)
            items[owner.id] = text
    result = []
    for day in sorted(shown.keys() | system.keys(), reverse=True):
        # newest first: the dict is in time order, the last inserted is the newest
        result.append(DayGroup(day, list(reversed(shown.get(day, {}).values())), len(system.get(day, ()))))
    return result


def last_update_of(entry: Entry, apt_events: list[AptEvent], flatpak_events: list[FlatpakEvent],
                   records: list[dict]) -> datetime | None:
    """When this entry was last updated (an install is not an update), or None."""

    mine = [when for when, owner, _, _ in _updates_in_time_order([entry], apt_events, flatpak_events, records)
            if owner is not None]
    return mine[-1] if mine else None
