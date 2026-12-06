"""What apt knows about packages: installed and candidate version, where the candidate comes from, its download size,
hold state and translated short description. Reads apt's cache through `apt_pkg` (no network, no root)."""

from __future__ import annotations

import time
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path

STAMP = Path("/var/lib/apt/periodic/update-success-stamp")
LISTS = Path("/var/lib/apt/lists")
DISTRO_ORIGINS = frozenset({"Ubuntu", "linuxmint"})
CARAMOS_ORIGIN = "LP-PPA-vietnamlinuxfamily-caram-os"


@dataclass(frozen=True)
class AptView:
    installed: str
    candidate: str
    origin: str  # "distro", "caramos-repo", "other:<origin or site>" or "local"
    download_bytes: int
    held: bool  # on hold in dpkg
    summary: str  # the candidate's short description in the current locale, or ""


class AptUnavailable(RuntimeError):
    """apt_pkg cannot be imported or apt's cache cannot be opened."""


def origin_of(origin: str, label: str, site: str) -> str:
    """Name of a package source. dpkg's own status file has no origin, label or site: such a package came from a file."""

    if origin in DISTRO_ORIGINS:
        return "distro"
    if origin == CARAMOS_ORIGIN:
        return "caramos-repo"
    if not (origin or label or site):
        return "local"
    return f"other:{origin or site}"


def _candidate_origin(version) -> str:
    for package_file, _ in version.file_list:
        found = origin_of(package_file.origin, package_file.label, package_file.site)
        if found != "local":
            return found
    return "local"


def read_apt_views(names: Iterable[str] | None = None) -> dict[str, AptView]:
    """Views by package name. Without names: every installed package (walks the whole cache). With names: only those
    the cache knows and that have a candidate, installed or not (to size a download), looked up by name."""

    try:
        import apt_pkg
        apt_pkg.init()
        cache = apt_pkg.Cache(None)
        depcache = apt_pkg.DepCache(cache)
        records = apt_pkg.PackageRecords(cache)
    except Exception as error:  # ImportError, apt_pkg.Error, SystemError
        raise AptUnavailable(str(error)) from error
    wanted = ([(package.name, package) for package in cache.packages] if names is None
              else [(n, cache[n]) for n in names if n in cache])
    views: dict[str, AptView] = {}
    for key, package in wanted:
        current = package.current_ver
        if names is None and current is None:
            continue
        candidate = depcache.get_candidate_ver(package)
        if candidate is None:
            continue
        summary = ""
        description = candidate.translated_description
        if description is not None and description.file_list:
            records.lookup(description.file_list[0])
            summary = records.short_desc or ""
        views[key] = AptView(current.ver_str if current else "", candidate.ver_str, _candidate_origin(candidate),
                             candidate.size, package.selected_state == apt_pkg.SELSTATE_HOLD, summary)
    return views


def apt_lists_age_hours(stamp: Path = STAMP, lists: Path = LISTS, now: float | None = None) -> float | None:
    """Hours since apt last updated its package lists (the success stamp, else the lists folder); None if unknown."""

    for path in (stamp, lists):
        try:
            modified = path.stat().st_mtime
        except OSError:
            continue
        return max(0.0, ((time.time() if now is None else now) - modified) / 3600)
    return None
