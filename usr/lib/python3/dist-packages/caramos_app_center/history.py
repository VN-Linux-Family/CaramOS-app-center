"""The recent-updates list (Updates page): what was updated on this computer in the last 30 days, grouped by day;
and the History page's list (change_days): what was installed, removed and updated in the last 90 days.

It reads apt's `Upgrade:` lines, Flatpak's update records and the App Center helper's own log (`history.jsonl`, one JSON
object per line, written by the root helper through `append_record`). It also shows what the computer updated by
itself, because apt's log has no author for those runs. Installs and removals are not updates. No GTK here."""

from __future__ import annotations

import json
import os
import re
from dataclasses import asdict, dataclass, replace
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Callable, Mapping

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


# The History page (ui/history.py): what was installed, removed and updated ------------------------------------------

CHANGE_DAYS = 90
# Changes of one thing this close together are one: the helper's record and apt's line of one install, or the
# packages of one app updated together.
_MERGE = timedelta(minutes=30)
# Flatpak's history lists runtimes and their extensions beside the apps; their ids have one of these parts.
_RUNTIME_PARTS = frozenset({"Platform", "Sdk", "GL", "GL32", "Locale", "Debug", "Sources", "Codecs", "openh264",
                            "ffmpeg-full", "VAAPI", "Extension", "Compat", "KStyle", "PlatformTheme", "Gtk3theme",
                            "Icontheme", "WaylandDecoration"})
# Packages that are a part of an app (its translations, help, a language's dictionary), installed or removed beside
# it, often by the language settings: the app itself was not installed then.
_PART_PACKAGE = re.compile(r"^(language-pack|hunspell|hyphen|mythes)-|-(locale|l10n|help|langpack)-|-doc$")
_FLATPAK_KINDS = {"install": "install", "uninstall": "remove", "update": "update"}
_RECORD_KINDS = {"install": "install", "remove": "remove", "recipe-reinstall": "update"}
# The helper's records of installer files a person opened (local_install.py): they carry the app's name, which the
# catalog does not know.
_FILE_RECORD_KINDS = {"deb-install": "install", "appimage-install": "install", "appimage-remove": "remove"}


@dataclass(frozen=True)
class Change:
    time: datetime
    kind: str             # "install", "remove" or "update"
    name: str             # the app's name; a package or Flatpak id when nothing better is known
    version: str = ""     # an update's new version, as display_version shows it
    entry_id: str = ""    # the entry of the computer it is now (its page opens), or ""
    catalog_id: str = ""  # the App Center's own app it is, or ""
    package: str = ""     # the apt package, when it is one
    icon: str = ""        # a name of the icon theme (an app of the Ubuntu archive), or ""


@dataclass(frozen=True)
class ChangeDay:
    day: date
    changes: list[Change]  # newest first
    system_count: int      # packages and runtimes updated that belong to no app


def _is_runtime(app_id: str) -> bool:
    return bool(_RUNTIME_PARTS & set(app_id.split(".")))


def change_days(entries: list[Entry], catalog_apps, apt_events: list[AptEvent], flatpak_events: list[FlatpakEvent],
                records: list[dict], now: datetime, days: int = CHANGE_DAYS,
                archive: Callable[[], Mapping[str, tuple[str, str]]] | None = None,
                since: datetime | None = None) -> list[ChangeDay]:
    """What was installed, removed and updated in the last `days` days, newest day first. Apps show by name; the
    updates of packages that belong to no app are only counted, and the libraries apt brings or takes along are left
    out. archive() gives {package: (name, icon name)} of the Ubuntu archive's apps: asked once, only when a package is
    no app of the computer nor of the catalog. since: when the system was installed; what the installer did before
    (the live session's tools it took away) is left out."""

    start = _local(now) - timedelta(days=days)
    if since is not None:
        start = max(start, since)
    apps = list(catalog_apps)
    by_package: dict[str, object] = {}
    for app in apps:
        for package in (app.targets if app.method == "apt" else ()):
            by_package.setdefault(package, app)
        if app.detect and app.detect.get("deb"):
            by_package.setdefault(app.detect["deb"], app)
    by_flatpak = {target: app for app in apps if app.method == "flatpak" for target in app.targets}
    by_id = {app.id: app for app in apps}
    owners: dict[str, Entry] = {}
    for entry in entries:
        for package in entry.packages:
            owners.setdefault(package, entry)
    flatpak_entries = {e.flatpak_id: e for e in entries if e.flatpak_id}
    # .deb files the App Center installed: package -> the name the page gave it (their removal is an app's too).
    file_debs = {str(record["items"][0]): str(record.get("name") or record["items"][0]) for record in records
                 if record.get("action") == "deb-install" and record.get("ok") is True
                 and isinstance(record.get("items"), list) and record["items"]}
    file_images = {e.appimage.split("/")[3]: e for e in entries
                   if e.appimage.startswith("/opt/caramos-apps/file-") and e.appimage.count("/") == 4}
    catalog_entries = {e.catalog_id: e for e in entries if e.catalog_id}
    known: dict[str, tuple[str, str]] | None = None

    def archive_app(package: str) -> tuple[str, str] | None:
        nonlocal known
        if known is None:
            try:
                known = dict(archive()) if archive is not None else {}
            except Exception:  # noqa: BLE001 - the names are a nicety; the package name stands in
                known = {}
        return known.get(package)

    found: list[Change] = []
    system: dict[date, set[str]] = {}

    def add(when: datetime, kind: str, *, entry: Entry | None = None, app=None, package: str = "", version: str = "",
            name: str = "", icon: str = "") -> None:
        entry = entry or (catalog_entries.get(app.id) if app is not None else None)
        found.append(Change(when, kind, app.name if app is not None else entry.name if entry is not None else
                            name or package, display_version(version) if version else "",
                            entry.id if entry is not None else "", app.id if app is not None else "", package, icon))

    def is_app(entry: Entry | None, app) -> bool:
        return app is not None or (entry is not None and entry.tab == Tab.YOURS)

    for event in apt_events:
        when, recent = event.start, event.start >= start
        for package, _, automatic in event.installed:
            if automatic or _PART_PACKAGE.search(package):
                continue
            entry, app = owners.get(package), by_package.get(package)
            if not recent:
                continue
            if is_app(entry, app):
                add(when, "install", entry=entry, app=app, package=package)
            elif entry is None and (archived := archive_app(package)) is not None:
                add(when, "install", package=package, name=archived[0], icon=archived[1])
        for package, _, new in event.upgraded if recent else ():
            entry, app = owners.get(package), by_package.get(package)
            if is_app(entry, app):
                add(when, "update", entry=entry, app=app, package=package, version=new)
            else:
                system.setdefault(when.date(), set()).add(package)
        for package in event.removed if recent else ():
            if _PART_PACKAGE.search(package):
                continue
            app, back = by_package.get(package), owners.get(package)   # back: installed again since
            archived = archive_app(package) if app is None and package not in file_debs else None
            # Only apps: packages the CaramOS installer or someone in a terminal took away are no app to install again.
            if app is not None or archived is not None or package in file_debs:
                add(when, "remove", entry=back if is_app(back, None) else None, app=app, package=package,
                    name=archived[0] if archived else file_debs.get(package, ""), icon=archived[1] if archived else "")
    for event in flatpak_events:
        kind = _FLATPAK_KINDS.get((event.change.split() or [""])[-1])
        if kind is None or event.time < start or not event.app_id:
            continue
        entry, app = flatpak_entries.get(event.app_id), by_flatpak.get(event.app_id)
        if is_app(entry, app):
            add(event.time, kind, entry=entry, app=app)
        elif _is_runtime(event.app_id) or entry is not None:
            if kind == "update":
                system.setdefault(event.time.date(), set()).add(event.app_id)
        else:
            add(event.time, kind, name=event.app_id.rsplit(".", 1)[-1])
    for record in records:
        when, kind = _record_time(record), _RECORD_KINDS.get(str(record.get("action")))
        file_kind = _FILE_RECORD_KINDS.get(str(record.get("action")))
        items = record.get("items") if isinstance(record.get("items"), list) else []
        if file_kind and when is not None and when >= start and record.get("ok") is True and items:
            item, name = str(items[0]), str(record.get("name") or items[0])
            if record.get("action") == "deb-install":
                add(when, file_kind, entry=owners.get(item), app=by_package.get(item), package=item, name=name)
            else:
                add(when, file_kind, entry=file_images.get(item) if file_kind == "install" else None, name=name)
            continue
        if when is None or kind is None or when < start or record.get("ok") is not True:
            continue
        for item in record.get("items") if isinstance(record.get("items"), list) else ():
            if str(item) in by_id:
                add(when, kind, app=by_id[str(item)])

    merged: list[Change | None] = []
    last: dict[tuple[str, str], int] = {}
    for change in sorted(found, key=lambda change: change.time):
        identity = change.catalog_id or change.entry_id or change.package or change.name
        key = (change.kind, identity)
        # Installing an app updates some of its packages too: that is its install, not an update besides.
        installed = last.get(("install", identity))
        if change.kind == "update" and installed is not None and change.time - merged[installed].time <= _MERGE:
            continue
        updated = last.get(("update", identity))
        if change.kind == "install" and updated is not None and change.time - merged[updated].time <= _MERGE:
            merged[updated] = None
            del last[("update", identity)]
        index = last.get(key)
        if index is not None and change.time - merged[index].time <= _MERGE:
            kept = merged[index]
            merged[index] = replace(change, version=change.version or kept.version,
                                    entry_id=change.entry_id or kept.entry_id, package=kept.package or change.package,
                                    icon=change.icon or kept.icon)
            continue
        last[key] = len(merged)
        merged.append(change)
    by_day: dict[date, list[Change]] = {}
    for change in filter(None, merged):
        by_day.setdefault(change.time.date(), []).append(change)
    return [ChangeDay(day, list(reversed(by_day.get(day, []))), len(system.get(day, ())))
            for day in sorted(by_day.keys() | system.keys(), reverse=True)]


def change_day_to_dict(group: ChangeDay) -> dict:
    return {"day": group.day.isoformat(), "system_count": group.system_count,
            "changes": [{**asdict(change), "time": change.time.isoformat(timespec="seconds")}
                        for change in group.changes]}


def change_day_from_dict(data: dict) -> ChangeDay:
    return ChangeDay(date.fromisoformat(data["day"]),
                     [Change(**{**change, "time": datetime.fromisoformat(change["time"])}) for change in data["changes"]],
                     int(data["system_count"]))
