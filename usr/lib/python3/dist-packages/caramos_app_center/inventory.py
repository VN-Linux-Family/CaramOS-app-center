"""The scan child: reads the computer, classifies, optionally measures RAM, prints ONE JSON line and exits.

The window never scans in its own process (a scan reads thousands of files and runs a dozen commands, on machines
with 2 GB of RAM): it starts `nice -n 10 python3 -m caramos_app_center.inventory` and parses the line. A source that
cannot be read adds its name to `errors` and stays empty; the child still exits 0.
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import time
import urllib.request
from collections.abc import Callable, Mapping
from concurrent.futures import Future, ThreadPoolExecutor
from dataclasses import asdict, dataclass, field, replace
from datetime import datetime
from pathlib import Path

from . import (apt_apps, aptview, desktop_files, detect, flatpak_info, history, i18n, memory, pkgdb, protected,
               recipe_updates,
               scan_cache, units, updates, webapp, zalo_release)
from .catalog import Catalog, data_dir, load_catalog
from .classify import ZALO_APPIMAGE, Rules, Sources, build_entries, load_rules
from .desktop_files import AutostartItem, Launcher
from .detect import Runner
from .history import ChangeDay, DayGroup
from .model import Entry, entry_from_dict, entry_to_dict
from .pkgdb import Package
from .units import Unit
from .updates import UpdatesView

SCHEMA = 1
FAKE_ENV = "CARAMOS_APP_CENTER_FAKE_INVENTORY"
UPDATE_MODES = ("none", "local", "network")
WORKERS = 6  # the steps mostly wait for commands, so more threads than cores is fine
# Steps whose failure is reported under another name (two steps read one source).
ERROR_NAMES = {"units-show-system": "units-system", "units-files-system": "units-system",
               "units-show-user": "units-user", "units-files-user": "units-user", "ram-read": "ram"}
# dpkg records the spelling a package shipped; the system reads the other (merged /usr).
HISTORY_JSONL = "/var/log/caramos-app-center/history.jsonl"
ALIAS_DIRS = (("/usr/bin/", "/bin/"), ("/usr/sbin/", "/sbin/"), ("/usr/lib/", "/lib/"))


@dataclass(frozen=True)
class Inventory:
    entries: list[Entry]
    units: list[Unit]
    autostart: list[AutostartItem]
    baseline_known: bool
    apt_lists_age_hours: float | None
    scanned_at: str
    errors: list[str]
    # What the scan read, for the updates and history steps; not part of the JSON the window gets.
    sources: Sources | None = field(default=None, compare=False, repr=False)
    # The History page: what was installed, removed and updated (history.change_days).
    changes: list[ChangeDay] = field(default_factory=list)


def _rooted(root: Path, path: str | Path) -> Path:
    return root / str(path).lstrip("/")


def _unrooted(root: Path, path: str) -> str:
    """The real path of something found under `root` (tests build a temporary root); "" stays ""."""

    prefix = str(root).rstrip("/")
    return path[len(prefix):] if prefix and path.startswith(prefix + "/") else path


def _is_under(path: str, folder: str) -> bool:
    return bool(folder) and path.startswith(folder.rstrip("/") + "/")


def _spellings(path: str) -> list[str]:
    found = [path]
    for usr, plain in ALIAS_DIRS:
        if path.startswith(usr):
            found.append(plain + path[len(usr):])
        elif path.startswith(plain):
            found.append(usr + path[len(plain):])
    return found


OWNERS_CACHE = "owners.json"
APT_VIEWS_CACHE = "apt-views.json"


# dpkg never owns anything here, and the names are per run or per person (an AppImage mounts under /tmp/.mount_<random>).
UNOWNABLE_DIRS = ("/tmp", "/var/tmp", "/run", "/media", "/mnt", "/proc", "/sys", "/dev")
MAX_KEPT_OWNERS = 20_000  # a real system asks about 1,500 spellings; past this the file starts again
OWNER_SENTINEL = "/usr/bin/dpkg-query"  # owned by dpkg: its presence in an answer shows dpkg really answered


def _owners_of(paths: set[str], run: Runner, known: dict[str, str] | None = None, learned: dict[str, str] | None = None,
               home: str = "") -> dict[str, str]:
    """Owner of each spelling of `paths`; paths under `home` and under UNOWNABLE_DIRS are left out (dpkg never owns them, and
    the kept file must hold nothing of the person or of one run). With `known` (the kept answers, "" for no owner) only the spellings missing there are
    asked and the new answers go into `learned`. Every query then also asks for OWNER_SENTINEL: an answer without it
    came from a failed command and is not kept; one with it is definitive, so "no owner" is kept too."""

    skipped = (home, *UNOWNABLE_DIRS)
    wanted = sorted({spelling for path in paths if path and not any(_is_under(path, folder) for folder in skipped)
                     for spelling in _spellings(path)})
    if known is None or learned is None:
        return pkgdb.owners(wanted, run)
    missing = [spelling for spelling in wanted if spelling not in known]
    size = pkgdb.OWNER_CHUNK - 1  # room for the sentinel: pkgdb.owners must not split a query in two
    for start in range(0, len(missing), size):
        chunk = missing[start:start + size]
        found = pkgdb.owners(chunk if OWNER_SENTINEL in chunk else [*chunk, OWNER_SENTINEL], run)
        if OWNER_SENTINEL in found:
            learned.update({spelling: found.get(spelling, "") for spelling in chunk})
    answers = {**known, **learned}
    return {spelling: answers[spelling] for spelling in wanted if answers.get(spelling)}


def _read_zalo_state(path: Path) -> tuple[dict | None, float | None]:
    try:
        state = json.loads(path.read_text(encoding="utf-8"))
        return (state, path.stat().st_mtime) if isinstance(state, dict) else (None, None)
    except (OSError, ValueError):
        return None, None


def _timed(timings: dict[str, float] | None, name: str, read: Callable[[], object]) -> tuple[bool, object]:
    """Run one step: (ok, result). A failing step is not fatal; its wall time goes into `timings`."""

    started = time.monotonic()
    try:
        return True, read()
    except Exception:  # a broken source must not stop the scan
        return False, None
    finally:
        if timings is not None:
            timings[name] = round(time.monotonic() - started, 3)


def collect_sources(*, catalog: Catalog, home: Path, environ: Mapping[str, str], run: Runner,
                    apt_reader: Callable[[list[str]], dict[str, aptview.AptView]] = aptview.read_apt_views,
                    root: Path = Path("/"), timings: dict[str, float] | None = None,
                    cache_dir: Path | None = None) -> tuple[Sources, list[str]]:
    sources, errors, _ = _collect(catalog=catalog, home=home, environ=environ, run=run, apt_reader=apt_reader,
                                  root=root, timings=timings, with_ram=False, cache_dir=cache_dir)
    return sources, errors


def _collect(*, catalog: Catalog, home: Path, environ: Mapping[str, str], run: Runner,
             apt_reader: Callable[[list[str]], dict[str, aptview.AptView]], root: Path,
             timings: dict[str, float] | None, with_ram: bool, cache_dir: Path | None = None
             ) -> tuple[Sources, list[str], tuple[list[memory.Proc], dict[str, str]] | None]:
    """Fill a Sources bundle; with `with_ram`, also read the processes and the packages owning their programs (the
    third result), so that work overlaps with the rest. `root` is "/" except in tests, which build a root from fixtures.

    The steps that mostly wait (commands, apt's cache) run on a few threads. A step that needs another's result waits
    for it; steps are submitted so that what they wait for is already running. Results are stored, and errors listed,
    in the fixed order of the steps, whatever order the threads finish in. `timings` gets each step's wall seconds.

    With `cache_dir` the owners and the apt views are kept there between scans (see scan_cache). The kept answers are
    loaded before the pool starts; a step only hands back what it learned and the main thread saves, once, after the
    pool is done."""

    lang = i18n.ui_language(environ)
    names = desktop_files.desktop_names(environ)
    baseline = pkgdb.read_baseline(_rooted(root, pkgdb.BASELINE))
    futures: dict[str, Future] = {}
    home_path = _unrooted(root, str(home))
    owners_key = apt_cache_key = None
    known_owners: dict[str, str] | None = None
    known_views: dict[str, dict | None] = {}
    learned_owners: dict[str, str] = {}  # the owners step's new answers
    learned_exe_owners: dict[str, str] = {}  # the ram-read step's
    learned_views: dict[str, dict | None] = {}
    if cache_dir is not None:
        owners_key, apt_cache_key = scan_cache.dpkg_key(root), scan_cache.apt_key(root, environ)
        known_owners = scan_cache.load(cache_dir / OWNERS_CACHE, owners_key)
        known_views = scan_cache.load(cache_dir / APT_VIEWS_CACHE, apt_cache_key)

    def dep(name: str, default):
        """Result of a step this one waits for; `default` when that step failed."""

        ok, found = futures[name].result()
        return found if ok else default

    def packages() -> dict[str, Package]:
        found = pkgdb.read_packages(run)
        if not found:
            raise ValueError("no packages")  # a system always has some
        return found

    def launchers() -> list[Launcher]:
        dirs = [d if d.is_relative_to(home) else _rooted(root, d)
                for d in desktop_files.application_dirs(home, environ)]
        found = desktop_files.scan_launchers(dirs, names, lang)
        return [replace(item, path=_unrooted(root, item.path)) for item in found]

    def autostart() -> list[AutostartItem]:
        config = Path(environ.get("XDG_CONFIG_HOME") or home / ".config")
        system = [_rooted(root, d) for d in desktop_files.autostart_dirs(environ)]
        found = desktop_files.scan_autostart(system, config / "autostart", names, lang, home=home)
        return [replace(item, system_path=_unrooted(root, item.system_path),
                        hidden_system_paths=tuple(_unrooted(root, p) for p in item.hidden_system_paths),
                        user_path=_unrooted(root, item.user_path)) for item in found]

    def apt() -> dict[str, aptview.AptView]:
        wanted = sorted(dep("dpkg", {}))  # the keys of Sources.packages, `name:arch` for another architecture
        if not wanted:
            return {}
        if cache_dir is not None and all(name in known_views for name in wanted):
            try:
                return {name: aptview.AptView(**known_views[name]) for name in wanted if known_views[name] is not None}
            except (TypeError, ValueError):
                pass  # a broken kept file: ask apt
        views = apt_reader(wanted)
        if cache_dir is not None:
            learned_views.update({name: asdict(views[name]) if name in views else None for name in wanted})
        return views

    def owners() -> dict[str, str]:
        # Unit files come from listing the unit folders, not from systemctl: that is the slow call. A unit whose
        # fragment is elsewhere (/run, generators) stays unowned.
        found_launchers, found_autostart = dep("launchers", []), dep("autostart", [])
        paths = {l.path for l in found_launchers} | {f"{webapp.LAUNCHER_DIR}/{l.desktop_id}" for l in found_launchers}
        paths |= {p for i in found_autostart for p in (i.system_path, *i.hidden_system_paths)}
        paths |= set(units.unit_file_paths(root))
        if not dep("dpkg", {}):
            return {}
        return _owners_of(paths, run, known_owners, learned_owners if cache_dir is not None else None, home_path)

    def ram_read() -> tuple[list[memory.Proc], dict[str, str]]:
        procs = memory.read_processes(_rooted(root, "/proc"))
        return procs, _exe_owners(procs, run, known_owners, learned_exe_owners if cache_dir is not None else None,
                                  home_path)

    def program_files() -> dict[str, list[str]]:
        found, automatic = dep("dpkg", {}), dep("apt-states", set())
        info = _rooted(root, "/var/lib/dpkg/info")
        result: dict[str, list[str]] = {}
        for key, package in found.items():
            outside = key not in baseline if baseline is not None else key not in automatic
            files = pkgdb.program_files(pkgdb.package_files(package.name, package.arch, info)) if outside else []
            if files:
                result[key] = files
        return result

    def catalog_state() -> tuple:
        found, flatpaks = dep("dpkg", {}), dep("flatpak", [])
        zalo_path = _rooted(root, detect.ZALO_STATE_FILE)
        state, mtime = _read_zalo_state(zalo_path)
        flatpak_ids = {ref.app_id for ref in flatpaks if ref.kind == "app"}
        debs = {package.name for package in found.values()}
        web_dir = _rooted(root, webapp.LAUNCHER_DIR)
        zalo = detect.zalo_flavour(zalo_path)
        installed = {app.id for app in catalog.apps.values() if detect.is_installed(app, flatpak_ids, debs, zalo, web_dir)}
        web = {app.id: _unrooted(root, str(webapp.launcher_path(app.id, web_dir))) for app in catalog.apps.values()
               if app.method == "web" and webapp.is_launcher_of(webapp.launcher_path(app.id, web_dir), app.id)}
        return state, mtime, installed, web

    def appimage_files() -> tuple[dict[str, int], dict[str, float]]:
        """The size and modification time of each AppImage a launcher runs, Zalo's and the catalog's."""

        found = dep("launchers", [])
        sizes: dict[str, int] = {}
        mtimes: dict[str, float] = {}
        catalog_files = {app.detect["appimage"] for app in catalog.apps.values() if app.detect and "appimage" in app.detect}
        for path in {l.appimage for l in found if l.appimage} | {ZALO_APPIMAGE} | catalog_files:
            try:
                info = _rooted(root, path).stat()
            except OSError:
                continue
            sizes[path], mtimes[path] = info.st_size, info.st_mtime
        return sizes, mtimes

    # Submission order: the slow calls first, then what waits for an earlier step (a step only waits for steps above
    # it, so every wait is on a step already running).
    steps: dict[str, Callable[[], object]] = {
        "dpkg": packages,
        "units-files-system": lambda: units.unit_file_states("system", run),
        "flatpak": lambda: flatpak_info.read_flatpaks(run),
        "apt": apt,
        "units-show-system": lambda: units.show_units("system", run),
        "units-files-user": lambda: units.unit_file_states("user", run),
        "units-show-user": lambda: units.show_units("user", run),
        "flatpak-history": lambda: flatpak_info.read_history(run),
        "app-center-records": lambda: history.read_records(_rooted(root, HISTORY_JSONL)),
        "apt-history": lambda: pkgdb.read_apt_history(_rooted(root, "/var/log/apt")),
        "apt-states": lambda: pkgdb.parse_extended_states(
            _rooted(root, "/var/lib/apt/extended_states").read_text(encoding="utf-8", errors="replace")),
        "launchers": launchers,
        "autostart": autostart,
        "owners": owners,
        "program-files": program_files,
        "catalog": catalog_state,
        "appimage-files": appimage_files,
    }
    if with_ram:
        steps["ram-read"] = ram_read
    with ThreadPoolExecutor(max_workers=WORKERS) as pool:
        for name, read in steps.items():
            futures[name] = pool.submit(_timed, timings, name, read)
        results = {name: future.result() for name, future in futures.items()}
    if cache_dir is not None:
        if learned_owners or learned_exe_owners:
            new = {**learned_owners, **learned_exe_owners}
            kept = {**known_owners, **new}
            scan_cache.save(cache_dir / OWNERS_CACHE, owners_key, kept if len(kept) <= MAX_KEPT_OWNERS else new)
        if learned_views:
            scan_cache.save(cache_dir / APT_VIEWS_CACHE, apt_cache_key, learned_views)

    def value(name: str, default):
        ok, found = results[name]
        return found if ok else default

    def merged(scope: str) -> list[Unit]:
        if not (results[f"units-show-{scope}"][0] and results[f"units-files-{scope}"][0]):
            return []
        found = units.merge_units(scope, value(f"units-show-{scope}", []), value(f"units-files-{scope}", {}), root)
        return [replace(u, fragment=_unrooted(root, u.fragment)) for u in found]

    sources = Sources(packages=value("dpkg", {}), automatic=value("apt-states", set()), baseline=baseline,
                      apt_events=value("apt-history", []), launchers=value("launchers", []),
                      autostart=value("autostart", []),
                      units=merged("system") + merged("user"),
                      flatpaks=value("flatpak", []), flatpak_events=value("flatpak-history", []),
                      owners=value("owners", {}), program_files=value("program-files", {}),
                      app_center_records=value("app-center-records", []))
    sources.file_sizes, sources.file_mtimes = value("appimage-files", ({}, {}))
    views = value("apt", {})
    sources.apt_views = views
    # classify looks these up by bare package name; the native copy wins over another architecture's (`name:arch`).
    for key, view in sorted(views.items(), key=lambda item: ":" not in item[0]):
        bare = sources.packages[key].name if key in sources.packages else key
        sources.apt_origins[bare] = view.origin
        if view.summary:
            sources.apt_summaries[bare] = view.summary
    sources.zalo_state, sources.zalo_state_mtime, sources.catalog_installed, sources.web_launchers = value(
        "catalog", (None, None, set(), {}))
    errors = list(dict.fromkeys(ERROR_NAMES.get(name, name) for name in steps if not results[name][0]))
    return sources, errors, value("ram-read", None) if with_ram else None


def _exe_owners(procs: list[memory.Proc], run: Runner, known: dict[str, str] | None = None,
                learned: dict[str, str] | None = None, home: str = "") -> dict[str, str]:
    """Package owning each distinct program a process runs, by the path readlink gave."""

    exes = {p.exe for p in procs if p.exe.startswith("/")}
    found = _owners_of(exes, run, known, learned, home)
    return {exe: owner for exe in exes if (owner := next((found[s] for s in _spellings(exe) if s in found), ""))}


def scan(*, catalog: Catalog, rules: Rules, home: Path, environ: Mapping[str, str], run: Runner, with_ram: bool,
         apt_reader: Callable[[list[str]], dict[str, aptview.AptView]] = aptview.read_apt_views,
         root: Path = Path("/"), scanned_at: str | None = None, timings: dict[str, float] | None = None,
         cache_dir: Path | None = None) -> Inventory:
    """`rules` may carry a placeholder LockContext: the real one (running kernel, newest kernel, the session packages
    of every desktop, as the helper locks them) is read here. Only the real child passes `cache_dir`."""

    sources, errors, ram_inputs = _collect(catalog=catalog, home=home, environ=environ, run=run,
                                           apt_reader=apt_reader, root=root, timings=timings, with_ram=with_ram,
                                           cache_dir=cache_dir)
    started = time.monotonic()
    context = protected.lock_context(sources.packages, rules.protected, run(["uname", "-r"]).strip())
    entries = build_entries(sources, catalog, replace(rules, lock_context=context))
    if timings is not None:
        timings["classify"] = round(time.monotonic() - started, 3)
        started = time.monotonic()
    if ram_inputs is not None:
        try:
            procs, exe_owner = ram_inputs
            ram = memory.ram_by_entry(entries, sources.units, procs, exe_owner,
                                      cgroup_root=_rooted(root, units.CGROUP_ROOT))
            entries = [replace(e, ram_bytes=ram[e.id]) if e.id in ram else e for e in entries]
        except Exception:
            errors.append("ram")
        if timings is not None:
            timings["ram"] = round(time.monotonic() - started, 3)
    try:
        changes = history.change_days(entries, catalog.apps.values(), sources.apt_events, sources.flatpak_events,
                                      sources.app_center_records,
                                      datetime.fromisoformat(scanned_at) if scanned_at else datetime.now(),
                                      archive=lambda: _archive_apps(cache_dir, root, i18n.ui_language(environ)),
                                      since=None if scanned_at else _installed_at(root))
    except Exception:  # noqa: BLE001 - a log that cannot be read must not cost the whole scan
        changes = []
        errors.append("history")
    return Inventory(entries, sources.units, sources.autostart, sources.baseline is not None,
                     aptview.apt_lists_age_hours(_rooted(root, aptview.STAMP), _rooted(root, aptview.LISTS)),
                     scanned_at or datetime.now().astimezone().isoformat(timespec="seconds"), errors, sources, changes)


def _installed_at(root: Path) -> datetime | None:
    """When the system was installed: the installer writes the baseline last, after its own apt runs."""

    try:
        return datetime.fromtimestamp(_rooted(root, pkgdb.BASELINE).stat().st_mtime)
    except OSError:
        return None


def _archive_apps(cache_dir: Path | None, root: Path, lang: str) -> dict[str, tuple[str, str]]:
    """{package: (name, icon name)} of the Ubuntu archive's apps (apt_apps.py's cache, the one Find apps fills)."""

    if cache_dir is None:
        return {}
    dirs = [_rooted(root, folder) for folder in apt_apps.YAML_DIRS]
    return {app.package: (app.name(lang), app.icon_name) for app in apt_apps.load(cache_dir, dirs, lang=lang)}


def _unit_to_dict(unit: Unit) -> dict:
    data = asdict(unit)
    data["since"] = unit.since.isoformat() if unit.since else None
    return data


def _unit_from_dict(data: dict) -> Unit:
    return Unit(**{**data, "since": datetime.fromisoformat(data["since"]) if data.get("since") else None})


def _strict_run(args: list[str]) -> str:
    """Like detect._run, but a failing command raises: a Flatpak remote that cannot be reached must not look like
    "no updates"."""

    return subprocess.run(args, check=True, capture_output=True, text=True, timeout=60).stdout


def _app_version(run: Runner) -> str:
    return run(["dpkg-query", "-W", "-f=${Version}", "caramos-app-center"]).strip() or "dev"


def _fetch_zalo_releases(version: str) -> list:
    """GET only, the releases API of the recipe, a plain User-Agent and nothing about the person."""

    request = urllib.request.Request(zalo_release.API_URL, method="GET", headers={
        "Accept": "application/vnd.github+json", "User-Agent": f"CaramOS-App-Center/{version}"})
    with urllib.request.urlopen(request, timeout=20) as response:
        return json.load(response)


def updates_and_history(inventory: Inventory, protected_rules: protected.Protected, *, mode: str, now: datetime,
                        cache_file: Path, run: Runner | None = None, strict_run: Callable[[list[str]], str] = _strict_run,
                        fetch_zalo: Callable[[], list] | None = None, catalog: Catalog | None = None,
                        check_recipes: Callable[..., tuple[dict, bool]] = recipe_updates.recipes_update
                        ) -> tuple[Inventory, UpdatesView | None, list[DayGroup]]:
    """The Updates page data and the recent-updates list. "local" uses only what is on the computer (apt's cache and the
    answers kept in `cache_file`); "network" also asks the Flatpak remotes and, at most once every 6 hours, GitHub for
    Zalo and the developers' servers for the apps spec recipes download (recipe_updates.py, with `catalog`). A failed
    network step adds "flatpak-updates", "zalo" or "recipes" to the errors (the inventory returned has them) and keeps
    the cached answer. "none" gives nothing."""

    sources = inventory.sources
    if mode == "none" or sources is None:
        return inventory, None, []
    errors = list(inventory.errors)
    flatpak = updates.flatpak_cached(cache_file)
    zalo = updates.zalo_cached(sources.zalo_state, cache_file)
    versions = {name: package.version for name, package in sources.packages.items()}
    recipes = recipe_updates.recipes_cached(catalog, sources.catalog_installed, cache_file,
                                            packages=versions) if catalog else {}
    stamp = now.timestamp()
    online_failed = False
    if mode == "local":
        # Updated outside the App Center since that check: Flatpak's history says so, so the row goes.
        flatpak = updates.prune_flatpak_updated(flatpak, updates.flatpak_checked(cache_file), sources.flatpak_events)
    if mode == "network":
        before = len(errors)
        if any(entry.flatpak_id for entry in inventory.entries):
            try:
                flatpak = flatpak_info.read_updates(strict_run)
                updates.save_flatpak(cache_file, flatpak, stamp)
            except Exception:  # offline, no remote, a missing flatpak program
                errors.append("flatpak-updates")
                # The check failed: the cached list stays, without what Flatpak's history shows updated since.
                flatpak = updates.prune_flatpak_updated(flatpak, updates.flatpak_checked(cache_file),
                                                        sources.flatpak_events)
        failed: list[bool] = []

        def fetch() -> list:
            try:
                return (fetch_zalo or (lambda: _fetch_zalo_releases(_app_version(run or _run_any))))()
            except Exception:
                failed.append(True)
                raise

        zalo = updates.zalo_update(sources.zalo_state, cache_file, stamp, fetch)
        if failed:
            errors.append("zalo")
        if catalog is not None:
            recipes, recipes_failed = check_recipes(catalog, sources.catalog_installed, cache_file, stamp,
                                                    packages=versions)
            if recipes_failed:
                errors.append("recipes")
        online_failed = len(errors) > before
        if not online_failed:
            updates.save_online(cache_file, stamp)
    apt = updates.apt_updates(sources.apt_views, protected_rules)
    online = updates.online_checked(cache_file)
    checked_at = datetime.fromtimestamp(online).astimezone().isoformat(timespec="seconds") if online is not None else ""
    view = updates.group_updates(inventory.entries, apt, flatpak, zalo, checked_at=checked_at,
                                 apt_lists_age_hours=inventory.apt_lists_age_hours, online_failed=online_failed,
                                 recipes=recipes)
    recent = history.recent_updates(inventory.entries, sources.apt_events, sources.flatpak_events,
                                    sources.app_center_records, now)
    return replace(inventory, errors=list(dict.fromkeys(errors))), view, recent


def scan_output(inventory: Inventory, updates_view: UpdatesView | None, recent: list[DayGroup]) -> str:
    return json.dumps({
        "schema": SCHEMA,
        "inventory": {
            "entries": [entry_to_dict(e) for e in inventory.entries],
            "units": [_unit_to_dict(u) for u in inventory.units],
            "autostart": [asdict(a) for a in inventory.autostart],
            "baseline_known": inventory.baseline_known,
            "apt_lists_age_hours": inventory.apt_lists_age_hours,
            "scanned_at": inventory.scanned_at,
            "errors": inventory.errors,
            "changes": [history.change_day_to_dict(day) for day in inventory.changes],
        },
        "updates": updates.view_to_dict(updates_view) if updates_view is not None else None,
        "history": [history.group_to_dict(group) for group in recent],
    }, ensure_ascii=False, separators=(",", ":"))


def _autostart_from_dict(data: dict) -> AutostartItem:
    return AutostartItem(**{**data, "hidden_system_paths": tuple(data.get("hidden_system_paths", ()))})


def parse_scan_output(text: str) -> tuple[Inventory, UpdatesView | None, list[DayGroup]]:
    """Raises ValueError on text that is not a schema 1 scan."""

    try:
        data = json.loads(text)
        if data["schema"] != SCHEMA:
            raise ValueError(f"unknown scan schema {data['schema']!r}")
        body = data["inventory"]
        inventory = Inventory([entry_from_dict(e) for e in body["entries"]], [_unit_from_dict(u) for u in body["units"]],
                              [_autostart_from_dict(a) for a in body["autostart"]], bool(body["baseline_known"]),
                              body["apt_lists_age_hours"], body["scanned_at"], list(body["errors"]),
                              changes=[history.change_day_from_dict(day) for day in body.get("changes", [])])
        updates_view = updates.view_from_dict(data["updates"]) if data["updates"] is not None else None
        recent = [history.group_from_dict(g) for g in data["history"]]
    except (KeyError, TypeError) as error:
        raise ValueError(f"not a scan: {error!r}") from error
    return inventory, updates_view, recent


def inventory_command(*, ram: bool, updates: str) -> list[str]:
    """The command the window starts."""

    command = ["nice", "-n", "10", sys.executable, "-m", "caramos_app_center.inventory"]
    if ram:
        command.append("--ram")
    if updates != "none":
        command += ["--updates", updates]
    if os.environ.get(FAKE_ENV):
        command += ["--fixture", os.environ[FAKE_ENV]]
    return command


def _run_any(args: list[str]) -> str:
    """detect._run drops the output of a command that exits non-zero; dpkg-query -S exits 1 for unowned paths."""

    return pkgdb.run_any(args) if args[:2] == ["dpkg-query", "-S"] else detect._run(args)


def _lower_priority() -> None:
    try:
        niceness = os.nice(0)
        if niceness < 10:
            os.nice(10 - niceness)
    except OSError:
        pass


def main(argv: list[str] | None = None, *,
         apt_reader: Callable[[list[str]], dict[str, aptview.AptView]] = aptview.read_apt_views) -> int:
    parser = argparse.ArgumentParser(prog="caramos_app_center.inventory", description=__doc__.splitlines()[0])
    parser.add_argument("--ram", action="store_true", help="measure the memory each entry uses")
    parser.add_argument("--updates", choices=UPDATE_MODES, default="none")
    parser.add_argument("--fixture", type=Path, help="print this file instead of scanning")
    parser.add_argument("--timing", action="store_true", help="print each step's wall seconds to stderr")
    parser.add_argument("--apt-sizes", nargs="+", metavar="NAME", help="print only {name: download bytes}")
    args = parser.parse_args(argv)
    if args.fixture:
        # Stored pretty-printed for readable diffs; printed as one compact line, like a real scan.
        sys.stdout.write(json.dumps(json.loads(args.fixture.read_text(encoding="utf-8")), ensure_ascii=False,
                                    separators=(",", ":")) + "\n")
        return 0
    _lower_priority()
    if args.apt_sizes:
        try:
            views = apt_reader(args.apt_sizes)
        except aptview.AptUnavailable:
            views = {}
        print(json.dumps({name: view.download_bytes for name, view in views.items()}))
        return 0
    environ = os.environ
    catalog = load_catalog(data_dir() / "catalog.json", recipe_dir=None)
    rules = load_rules(data_dir(), protected.LockContext("", "", ()), i18n.ui_language(environ))
    timings: dict[str, float] = {}
    started = time.monotonic()
    inventory = scan(catalog=catalog, rules=rules, home=Path.home(), environ=environ, run=_run_any,
                     with_ram=args.ram, timings=timings, cache_dir=updates.cache_dir(Path.home(), environ))
    step = time.monotonic()
    inventory, updates_view, recent = updates_and_history(
        inventory, rules.protected, mode=args.updates, now=datetime.now(),
        cache_file=updates.cache_dir(Path.home(), environ) / updates.UPDATES_CACHE, catalog=catalog)
    if args.updates != "none":
        timings["updates"] = round(time.monotonic() - step, 3)
    if args.timing:
        for name, seconds in timings.items():
            print(f"{name:16} {seconds:6.2f} s", file=sys.stderr)
        print(f"{'total':16} {time.monotonic() - started:6.2f} s", file=sys.stderr)
    sys.stdout.write(scan_output(inventory, updates_view, recent) + "\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
