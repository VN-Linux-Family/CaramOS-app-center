"""Which installed apps have a newer version, and how the Updates page groups them. No GTK here.

apt candidates come from python3-apt (aptview), so apt's pins and holds already apply. Kernel and graphics drivers are
never offered (CaramOS' background system updates install the kernel as one group, system_updates.py, or on an older
caramos-ota Linux Mint's Update Manager; Driver Check the drivers), and the CaramOS packages show as one row that
opens the Update Center. Flatpak and Zalo answers need the network; they are kept in a cache file so that the sidebar
count (`--updates local`) never touches it. GitHub allows 60 requests an hour per address and a school lab shares one,
so a computer asks about Zalo at most once every ZALO_CHECK_INTERVAL, whatever the answer was."""

from __future__ import annotations

import json
import os
import re
import tempfile
from collections.abc import Callable, Mapping
from dataclasses import dataclass, replace
from datetime import datetime
from pathlib import Path
from typing import TYPE_CHECKING

from . import zalo_release
from .aptview import AptView
from .classify import ZALO_APPIMAGE
from .history import display_version
from .model import (Entry, Kind, Tab, UpdateInfo, entry_from_dict, entry_to_dict, update_info_from_dict,
                    update_info_to_dict)
from .protected import Protected

if TYPE_CHECKING:
    from .inventory import Inventory   # inventory.py imports this module

ZALO_CHECK_INTERVAL = 6 * 3600
UPDATES_CACHE = "updates.json"
STALE_LISTS_HOURS = 24
CACHE_FOLDER = "caramos-app-center"


def cache_dir(home: Path, environ: Mapping[str, str]) -> Path:
    return Path(environ.get("XDG_CACHE_HOME") or home / ".cache") / CACHE_FOLDER


# --- the cache file: {"zalo": {"checked", "tag", "bytes"}, "flatpak": {"checked", "updates": [[where, id, version]]},
# "online": {"checked"}: the last check that reached the network, "recipes": {recipe: {"checked", "version", "bytes"}}
# (recipe_updates.py)}

def _read_cache(path: Path) -> dict:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _write_cache(path: Path, key: str, value: dict) -> None:
    """Replace one key; the file is replaced whole, so a reader never sees half of it. A cache that cannot be written
    only means asking again."""

    data = _read_cache(path) | {key: value}
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        fd, temporary = tempfile.mkstemp(dir=path.parent, prefix=path.name + ".")
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(data, handle)
        os.replace(temporary, path)
    except OSError:
        pass


def _section(path: Path, key: str) -> dict:
    found = _read_cache(path).get(key)
    return found if isinstance(found, dict) else {}


def save_flatpak(cache_file: Path, found: dict[tuple[str, str], str], now: float) -> None:
    _write_cache(cache_file, "flatpak", {"checked": now, "updates": [[w, i, v] for (w, i), v in sorted(found.items())]})


def save_online(cache_file: Path, now: float) -> None:
    """The time of the last check that reached the network (no network step failed)."""

    _write_cache(cache_file, "online", {"checked": now})


def online_checked(cache_file: Path) -> float | None:
    checked = _section(cache_file, "online").get("checked")
    return float(checked) if isinstance(checked, (int, float)) and not isinstance(checked, bool) else None


def flatpak_checked(cache_file: Path) -> float | None:
    """The time of the cached Flatpak check (epoch seconds), or None."""

    checked = _section(cache_file, "flatpak").get("checked")
    return float(checked) if isinstance(checked, (int, float)) and not isinstance(checked, bool) else None


def prune_flatpak_updated(found: dict[tuple[str, str], str], checked: float | None, events: list
                          ) -> dict[tuple[str, str], str]:
    """The cached Flatpak rows without the apps that Flatpak's history shows updated or installed after that check
    (by something besides the App Center: the Update Manager, the background updater). Event times are naive local
    datetimes; `checked` is an epoch, read in the same clock. Without a check time nothing is dropped."""

    if checked is None or not found:
        return found
    since = datetime.fromtimestamp(checked)
    done = {(event.installation, event.app_id) for event in events
            if event.change.split()[-1:] in (["update"], ["install"]) and event.time > since}
    return {key: version for key, version in found.items() if key not in done}


def flatpak_cached(cache_file: Path) -> dict[tuple[str, str], str]:
    rows = _section(cache_file, "flatpak").get("updates")
    found: dict[tuple[str, str], str] = {}
    for row in rows if isinstance(rows, list) else []:
        if isinstance(row, list) and len(row) == 3 and all(isinstance(cell, str) for cell in row):
            found[(row[0], row[1])] = row[2]
    return found


# --- Zalo

def _zalo_info(state: dict | None, cached: dict) -> UpdateInfo | None:
    current, latest = str((state or {}).get("tag") or ""), cached.get("tag")
    if not current or not isinstance(latest, str) or not latest:
        return None
    if _numbers(zalo_release.tag_version(latest)) <= _numbers(zalo_release.tag_version(current)):
        return None
    size = cached.get("bytes")
    return UpdateInfo(zalo_release.tag_version(current), zalo_release.tag_version(latest),
                      size if isinstance(size, int) else 0, "zalo")


def _numbers(version: str) -> tuple[int, ...]:
    return tuple(int(n) for n in re.findall(r"\d+", version))


def zalo_cached(state: dict | None, cache_file: Path) -> UpdateInfo | None:
    """The answer kept from the last check; never fetches."""

    return _zalo_info(state, _section(cache_file, "zalo"))


def zalo_update(state: dict | None, cache_file: Path, now: float, fetch: Callable[[], list]) -> UpdateInfo | None:
    """The newer Zalo, or None. `state` is /var/lib/caramos-ota/zalo-appimage.json (None: Zalo is not installed, so
    nothing is fetched). `fetch` returns the releases list and may raise: the cached answer stays, and the attempt
    counts, so a rate limit (HTTP 403 or 429) or a lost connection is not retried before the interval is over."""

    if not state or not state.get("tag"):
        return None
    cached = _section(cache_file, "zalo")
    checked = cached.get("checked")
    if not isinstance(checked, (int, float)) or not 0 <= now - checked < ZALO_CHECK_INTERVAL:
        try:
            found = zalo_release.latest_release(fetch())
        except Exception:  # HTTPError, URLError, timeouts, bad JSON: any failure keeps the old answer
            found = None
        cached = {**cached, "checked": now}
        if found:
            cached |= {"tag": found[0], "bytes": found[1]}
        _write_cache(cache_file, "zalo", cached)
    return _zalo_info(state, cached)


# --- apt

def _order(character: str) -> int:
    if character == "~":
        return -1
    if not character:
        return 0
    return ord(character) if character.isalpha() else ord(character) + 256


def _compare_part(left: str, right: str) -> int:
    """dpkg's comparison of one version part: letters and digits alternate; `~` sorts before everything."""

    while left or right:
        i = j = 0
        while (i < len(left) and not left[i].isdigit()) or (j < len(right) and not right[j].isdigit()):
            a = _order(left[i]) if i < len(left) and not left[i].isdigit() else 0
            b = _order(right[j]) if j < len(right) and not right[j].isdigit() else 0
            if a != b:
                return -1 if a < b else 1
            i, j = i + 1, j + 1
        left, right = left[i:], right[j:]
        i = j = 0
        while i < len(left) and left[i].isdigit():
            i += 1
        while j < len(right) and right[j].isdigit():
            j += 1
        a, b = int(left[:i] or 0), int(right[:j] or 0)
        if a != b:
            return -1 if a < b else 1
        left, right = left[i:], right[j:]
    return 0


def _split(version: str) -> tuple[int, str, str]:
    epoch, colon, rest = version.partition(":")
    if not colon or not epoch.isdigit():
        epoch, rest = "0", version
    upstream, _, revision = rest.rpartition("-") if "-" in rest else (rest, "", "")
    return int(epoch), upstream, revision


def version_newer(installed: str, candidate: str) -> bool:
    """Whether `candidate` is a later Debian version than `installed` (the order dpkg uses)."""

    a, b = _split(installed), _split(candidate)
    for left, right in ((a[0], b[0]), (a[1], b[1]), (a[2], b[2])):
        if isinstance(left, int):
            if left != right:
                return right > left
        elif (found := _compare_part(left, right)):
            return found < 0
    return False


@dataclass(frozen=True)
class AptUpdates:
    updates: dict[str, UpdateInfo]  # package -> versions, as apt writes them
    excluded: list[str]  # kernel and graphics driver packages that have a newer version and are left out
    update_center: list[str]  # CaramOS packages with a newer version: one row, opening the Update Center


def apt_updates(views: dict[str, AptView], protected: Protected) -> AptUpdates:
    found: dict[str, UpdateInfo] = {}
    excluded: list[str] = []
    update_center: list[str] = []
    for name in sorted(views):
        view = views[name]
        if not view.installed or not version_newer(view.installed, view.candidate):
            continue
        if protected.update_center(name):
            update_center.append(name)
        elif view.held:
            continue
        elif protected.no_upgrade(name):
            excluded.append(name)
        else:
            found[name] = UpdateInfo(view.installed, view.candidate, view.download_bytes, "apt")
    return AptUpdates(found, excluded, update_center)


def packages_to_upgrade(entry: Entry, apt: dict[str, UpdateInfo]) -> list[str]:
    return [package for package in entry.packages if package in apt]


def upgrade_packages(view: UpdatesView | None) -> dict[str, UpdateInfo]:
    """What an Update button may hand the helper's pkg-upgrade (rowmodel.entry_steps): package -> the update of its
    row, for the packages the apt rows carry (UpdateInfo.packages). apt_updates already left out the held packages
    (apt-get -y would refuse the whole job), the kernels and graphics drivers and the packages of the Update Center
    (the helper refuses them with no-upgrade); an entry's packages that are up to date are in no row. The system part
    has no Update button, and a Flatpak or Zalo row has no package."""

    if view is None:
        return {}
    return {package: info for _entry, info in view.apps if info.source == "apt" for package in info.packages}


def refresh_needed(age_hours: float | None) -> bool:
    """apt's package lists are older than a day, or their age is unknown."""

    return age_hours is None or age_hours > STALE_LISTS_HOURS


# --- the Updates page

@dataclass(frozen=True)
class UpdatesView:
    apps: list[tuple[Entry, UpdateInfo]]  # Yours-tab entries with a newer version; versions as a person reads them
    system: list[tuple[str, str, str]]  # (package, current, new) of the rest
    system_download_bytes: int
    excluded: list[str]
    caramos_update: bool
    checked_at: str  # ISO time of the last check that reached the network; "" when there never was one
    apt_lists_age_hours: float | None
    online_failed: bool = False  # a network scan whose Flatpak or Zalo step failed


def _shown(current: str, new: str) -> tuple[str, str]:
    """Both versions as a person reads them (`146.0.1` to `147.0`); when only the Debian revision differs, as written."""

    shown = display_version(current), display_version(new)
    return shown if shown[0] != shown[1] else (current, new)


def group_updates(entries: list[Entry], apt: AptUpdates, flatpak: Mapping[tuple[str, str], str],
                  zalo: UpdateInfo | None, *, checked_at: str, apt_lists_age_hours: float | None,
                  online_failed: bool = False, recipes: Mapping[str, UpdateInfo] | None = None) -> UpdatesView:
    """One row per Yours-tab entry: Zalo's AppImage first, then the newer version a spec recipe finds itself
    (recipes: catalog id -> update, recipe_updates.py), then its Flatpak, then its packages. Packages that belong to no
    row go to the system part."""

    rows: list[tuple[Entry, UpdateInfo]] = []
    used: set[str] = set()
    for entry in entries:
        if entry.tab != Tab.YOURS:
            continue
        mine = packages_to_upgrade(entry, apt.updates)
        if zalo is not None and entry.appimage == ZALO_APPIMAGE:
            rows.append((entry, zalo))
        elif recipes and entry.catalog_id and entry.catalog_id in recipes:
            rows.append((entry, recipes[entry.catalog_id]))
        elif entry.flatpak_id and (entry.flatpak_installation, entry.flatpak_id) in flatpak \
                and (not flatpak[(entry.flatpak_installation, entry.flatpak_id)]
                     or flatpak[(entry.flatpak_installation, entry.flatpak_id)] != entry.version):
            # The remote lists only apps that have an update; its version column is often empty (no release in the
            # app's appdata), and then the row has no new version number, whatever the installed version is.
            rows.append((entry, UpdateInfo(entry.version, flatpak[(entry.flatpak_installation, entry.flatpak_id)],
                                           0, "flatpak")))
        elif mine:
            first = apt.updates[mine[0]]
            size = sum(apt.updates[name].download_bytes for name in mine)
            rows.append((entry, UpdateInfo(*_shown(first.current, first.new), size, "apt", tuple(mine))))
        used.update(mine)
    rest = sorted(name for name in apt.updates if name not in used)
    system = [(name, *_shown(apt.updates[name].current, apt.updates[name].new)) for name in rest]
    return UpdatesView(rows, system, sum(apt.updates[name].download_bytes for name in rest), list(apt.excluded),
                       bool(apt.update_center), checked_at, apt_lists_age_hours, online_failed)


def updates_count(view: UpdatesView) -> int:
    """The number in the sidebar: the app rows, plus one for the system part."""

    return len(view.apps) + (1 if view.system else 0)


def without_updated(view: UpdatesView, entry_ids: set[str], *, system: bool = False) -> UpdatesView:
    """The page without the app rows of `entry_ids` (and, with `system`, without the system part), as it is right after
    an update, before the next scan says what is left. Every other field is as it was."""

    return replace(view, apps=[(entry, info) for entry, info in view.apps if entry.id not in entry_ids],
                   **({"system": [], "system_download_bytes": 0} if system else {}))


def with_updates(inventory: Inventory, view: UpdatesView | None) -> Inventory:
    """The scan with each entry's `update` set from the Updates page's app rows (by entry id) and cleared on every
    other entry, so the Update button of a row and of its page, and the "Có bản mới" filter, offer what the Updates
    page offers. No updates step (view None): no entry has one. A kernel or a driver never gets one (Linux Mint's
    Update Manager and Driver Check update them). The given scan is left as it was."""

    offered = {entry.id: info for entry, info in view.apps} if view is not None else {}

    def updated(entry: Entry) -> Entry:
        info = None if entry.kind in (Kind.KERNEL, Kind.DRIVER) else offered.get(entry.id)
        return entry if entry.update == info else replace(entry, update=info)

    return replace(inventory, entries=[updated(entry) for entry in inventory.entries])


def view_to_dict(view: UpdatesView) -> dict:
    return {"apps": [{"entry": entry_to_dict(e), "update": update_info_to_dict(i)} for e, i in view.apps],
            "system": [list(row) for row in view.system], "system_download_bytes": view.system_download_bytes,
            "excluded": view.excluded, "caramos_update": view.caramos_update, "checked_at": view.checked_at,
            "apt_lists_age_hours": view.apt_lists_age_hours, "online_failed": view.online_failed}


def view_from_dict(data: dict) -> UpdatesView:
    return UpdatesView([(entry_from_dict(row["entry"]), update_info_from_dict(row["update"])) for row in data["apps"]],
                       [(str(a), str(b), str(c)) for a, b, c in data["system"]], int(data["system_download_bytes"]),
                       [str(n) for n in data["excluded"]], bool(data["caramos_update"]), str(data["checked_at"]),
                       data["apt_lists_age_hours"], bool(data.get("online_failed", False)))
