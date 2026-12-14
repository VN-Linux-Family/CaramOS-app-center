"""Export the apps installed on this computer to a small file, and plan an import of such a file on another one.

No GTK here. The file comes from outside, so parse_list trusts nothing in it; the plan only ever hands the helper ids
that passed the catalog's own patterns.

The list keeps the source each app was installed from (owner 14/12, sources.py) by where it puts it: a catalog app
installed its own way under "catalog", the same app from Flathub under "flathub" (its Flathub id), from Ubuntu's archive
under "apt". An import installs each from there again. A catalog id is installed from the source its page recommends
when nothing more is known (the catalog's own way for every app today), so a list written before keeps working. An
app that is here from any of its sources counts as here: never a second copy."""

from __future__ import annotations

import json
import os
import subprocess
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import date, datetime

from . import detect, links
from . import sources as srcs
from .catalog import DEB_RE, ID_RE, Catalog
from .model import Entry, Kind, Origin

FORMAT = "caramos-apps"
VERSION = 1
MAX_ITEMS = 200
MAX_BYTES = 1024 * 1024
MAX_TEXT = 64
EXTENSION = ".caramos-apps"
SIMULATE_TIMEOUT = 120

KEYS = {"format", "version", "exported", "caramos", "edition", "catalog", "flathub", "apt"}
EDITIONS = {"", "cinnamon", "xfce"}

Simulate = Callable[[list[str]], dict[str, str]]


class AppListError(ValueError):
    """The file is not a list this App Center can read."""


@dataclass(frozen=True)
class AppList:
    caramos: str
    edition: str
    exported: str
    catalog: list[str]
    flathub: list[str]
    apt: list[str]


@dataclass(frozen=True)
class ImportPlan:
    catalog: list[str]
    flathub: list[str]
    apt: list[str]
    present: list[str]
    impossible: list[tuple[str, str]]


def file_name(today: date, stem: str) -> str:
    """The name an export offers: stem (in the App Center's language, ui/applist_page.py) and the day."""

    return f"{stem}-{today.isoformat()}{EXTENSION}"


def caramos_version(run: detect.Runner = detect._run) -> str:
    """Upstream part of the installed caramos-ota version (1.5.4.4 of 1.5.4.4-0caramos2), "" when unknown."""

    version = run(["dpkg-query", "-W", "-f=${Version}", "caramos-ota"]).strip()
    return version.rpartition("-")[0] or version


def edition(environ: Mapping[str, str]) -> str:
    desktop = environ.get("XDG_CURRENT_DESKTOP", "").lower()
    if "cinnamon" in desktop:
        return "cinnamon"
    return "xfce" if "xfce" in desktop else ""


def export_list(entries: list[Entry], *, caramos: str, edition: str, now: datetime, automatic: set[str]) -> dict:
    """What to set up elsewhere: catalog apps, Flathub apps and the packages somebody chose to install, on any tab of
    the scan. Flatpak runtimes (they come with their apps), packages apt pulled in, foreign-architecture copies, packages
    CaramOS updates added and anything with another origin are left out."""

    found: dict[str, set[str]] = {"catalog": set(), "flathub": set(), "apt": set()}
    for key, items in _exported(entries, automatic):
        found[key].update(items)
    return {"format": FORMAT, "version": VERSION, "exported": now.isoformat(timespec="seconds"), "caramos": caramos,
            "edition": edition, "catalog": sorted(found["catalog"]), "flathub": sorted(found["flathub"]),
            "apt": sorted(found["apt"])}


def export_count(entries: list[Entry], automatic: set[str]) -> int:
    """How many apps export_list writes, as the person sees them: an app of several packages (openssh-client and
    openssh-server are the one "SSH connections") counts once, as on the page that installs the backup."""

    return len({(key, items) for key, items in _exported(entries, automatic)})


def _exported(entries: list[Entry], automatic: set[str]):
    """(file key, the names it gets) for each entry export_list keeps."""

    for entry in entries:
        if entry.origin is Origin.CATALOG and entry.catalog_id:
            yield "catalog", frozenset((entry.catalog_id,))
        elif entry.origin is Origin.FLATHUB and entry.flatpak_id and entry.kind is not Kind.LIBRARY:
            yield "flathub", frozenset((entry.flatpak_id,))
        elif entry.origin in (Origin.DISTRO, Origin.CARAMOS_REPO) and entry.user_installed:
            packages = frozenset(p for p in entry.packages if p not in automatic and ":" not in p)
            if packages:
                yield "apt", packages


def _items(data: dict, key: str, valid: Callable[[object], bool]) -> list[str]:
    value = data[key]
    if not isinstance(value, list) or not all(isinstance(item, str) and valid(item) for item in value):
        raise AppListError(f"{key}: not a list of valid names")
    return list(dict.fromkeys(value))


def _text(data: dict, key: str) -> str:
    value = data[key]
    if not isinstance(value, str) or len(value) > MAX_TEXT:
        raise AppListError(f"{key}: not a short text")
    return value


def parse_list(text: str) -> AppList:
    if len(text.encode("utf-8", errors="replace")) > MAX_BYTES:
        raise AppListError("file too big")
    try:
        data = json.loads(text)
    except (ValueError, RecursionError) as error:
        raise AppListError("not JSON") from error
    if not isinstance(data, dict) or set(data) != KEYS:
        raise AppListError("unexpected keys")
    if data["format"] != FORMAT or type(data["version"]) is not int or data["version"] != VERSION:
        raise AppListError("not a CaramOS app list of this version")
    total = sum(len(data[key]) for key in ("catalog", "flathub", "apt") if isinstance(data[key], list))
    if total > MAX_ITEMS:
        raise AppListError("too many items")
    result = AppList(caramos=_text(data, "caramos"), edition=_text(data, "edition"), exported=_text(data, "exported"),
                     catalog=_items(data, "catalog", lambda s: bool(ID_RE.fullmatch(s))),
                     flathub=_items(data, "flathub", links.is_flathub_id),
                     apt=_items(data, "apt", lambda s: bool(DEB_RE.fullmatch(s))))
    if result.edition not in EDITIONS:
        raise AppListError("edition: unknown")
    return result


def _simulate_run(args: list[str]) -> str:
    """Stdout and stderr together whatever the exit code, in a fixed locale (apt translates its errors)."""

    env = {**os.environ, "LC_ALL": "C.UTF-8"}
    try:
        completed = subprocess.run(args, check=False, capture_output=True, text=True, env=env,
                                   timeout=SIMULATE_TIMEOUT)
    except (OSError, subprocess.TimeoutExpired):
        return ""
    return completed.stdout + completed.stderr


def _failed(output: str) -> bool:
    return (not output.strip() or "Unable to locate package" in output or "has no installation candidate" in output
            or any(line.startswith("E:") for line in output.splitlines()))


def _reason(output: str) -> str:
    if "Unable to locate package" in output or "has no installation candidate" in output:
        return "not-in-archive"
    if "remove is disabled" in output:
        return "would-remove"
    return "simulation-failed"


def simulate_install(packages: list[str], run: detect.Runner = _simulate_run) -> dict[str, str]:
    """Why a package cannot be installed (apt-get -s with --no-remove), missing from the result when it can.

    The runner returns stdout and stderr together. One run for all of them; only when it fails does each package get
    its own, to tell which one is the problem."""

    if not packages:
        return {}
    base = ["apt-get", "-s", "install", "--no-remove", "--"]
    combined = run([*base, *packages])
    if not _failed(combined):
        return {}
    result = {}
    for package in packages:
        output = combined if len(packages) == 1 else run([*base, package])
        if _failed(output):
            result[package] = _reason(output)
    # The packages fail together but not alone (they conflict): none of them has a clean simulation.
    return result or {package: "simulation-failed" for package in packages}


def plan_import(app_list: AppList, entries: list[Entry], catalog: Catalog, *,
                simulate: Simulate = simulate_install) -> ImportPlan:
    have_catalog = {e.catalog_id for e in entries if e.origin is Origin.CATALOG and e.catalog_id}
    have_flathub = {e.flatpak_id for e in entries if e.flatpak_id}
    have_packages = {p for e in entries for p in e.packages}

    def app_here(app) -> bool:
        """Installed from any of its sources (its own way, Flathub, Ubuntu's archive)."""

        return bool(srcs.installed_sources(srcs.sources_of(app), installed_ids=have_catalog, flatpaks=have_flathub,
                                           debs=have_packages))

    present: list[str] = []
    impossible: list[tuple[str, str]] = []
    to_catalog, to_flathub, candidates = [], [], []
    for app_id in app_list.catalog:
        if app_id in have_catalog:
            present.append(app_id)
        elif app_id not in catalog.apps:
            impossible.append((app_id, "unknown-app"))
        elif app_here(catalog.apps[app_id]):
            present.append(app_id)
        else:
            source = srcs.recommended(catalog.apps[app_id])
            if source.own:
                to_catalog.append(app_id)
            elif source.key == srcs.FLATHUB_KEY:
                to_flathub.append(source.app.flatpak_id)
            else:
                candidates.extend(source.app.targets)
    for flathub_id in app_list.flathub:
        twin = srcs.app_of_source(catalog, flatpak_id=flathub_id)
        here = flathub_id in have_flathub or (twin is not None and app_here(twin[0]))
        (present if here else to_flathub).append(flathub_id)
    for package in app_list.apt:
        twin = srcs.app_of_source(catalog, package=package)
        here = package in have_packages or (twin is not None and app_here(twin[0]))
        (present if here else candidates).append(package)
    reasons = simulate(candidates) if candidates else {}
    apt = [p for p in candidates if p not in reasons]
    impossible.extend((p, reasons[p]) for p in candidates if p in reasons)
    return ImportPlan(catalog=to_catalog, flathub=to_flathub, apt=apt, present=present, impossible=impossible)


def import_step(plan: ImportPlan) -> tuple[str, list[str]]:
    """One batch request, so the password is asked once."""

    return ("batch", [*(f"install={i}" for i in plan.catalog), *(f"flathub-install={i}" for i in plan.flathub),
                      *(f"pkg-install={i}" for i in plan.apt)])
