"""The scan child: reads the computer, classifies, optionally measures RAM, prints ONE JSON line and exits.

The window never scans in its own process (a scan reads thousands of files and runs a dozen commands, on machines
with 2 GB of RAM): it starts `nice -n 10 python3 -m caramos_app_center.inventory` and parses the line. A source that
cannot be read adds its name to `errors` and stays empty; the child still exits 0.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
from collections.abc import Callable, Mapping
from concurrent.futures import Future, ThreadPoolExecutor
from dataclasses import asdict, dataclass, replace
from datetime import datetime
from pathlib import Path

from . import aptview, desktop_files, detect, flatpak_info, i18n, memory, pkgdb, protected, units, webapp
from .catalog import Catalog, data_dir, load_catalog
from .classify import ZALO_APPIMAGE, Rules, Sources, build_entries, load_rules
from .desktop_files import AutostartItem, Launcher
from .detect import Runner
from .model import Entry, entry_from_dict, entry_to_dict
from .pkgdb import Package
from .units import Unit

SCHEMA = 1
FAKE_ENV = "CARAMOS_APP_CENTER_FAKE_INVENTORY"
UPDATE_MODES = ("none", "local", "network")
WORKERS = 6  # the steps mostly wait for commands, so more threads than cores is fine
# Steps whose failure is reported under another name (two steps read one source).
ERROR_NAMES = {"units-show-system": "units-system", "units-files-system": "units-system",
               "units-show-user": "units-user", "units-files-user": "units-user", "ram-read": "ram"}
# dpkg records the spelling a package shipped; the system reads the other (merged /usr).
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


def _rooted(root: Path, path: str | Path) -> Path:
    return root / str(path).lstrip("/")


def _unrooted(root: Path, path: str) -> str:
    """The real path of something found under `root` (tests build a temporary root); "" stays ""."""

    prefix = str(root).rstrip("/")
    return path[len(prefix):] if prefix and path.startswith(prefix + "/") else path


def _spellings(path: str) -> list[str]:
    found = [path]
    for usr, plain in ALIAS_DIRS:
        if path.startswith(usr):
            found.append(plain + path[len(usr):])
        elif path.startswith(plain):
            found.append(usr + path[len(plain):])
    return found


def _owners_of(paths: set[str], run: Runner) -> dict[str, str]:
    wanted = sorted({spelling for path in paths if path for spelling in _spellings(path)})
    return pkgdb.owners(wanted, run)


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
                    root: Path = Path("/"), timings: dict[str, float] | None = None) -> tuple[Sources, list[str]]:
    sources, errors, _ = _collect(catalog=catalog, home=home, environ=environ, run=run, apt_reader=apt_reader,
                                  root=root, timings=timings, with_ram=False)
    return sources, errors


def _collect(*, catalog: Catalog, home: Path, environ: Mapping[str, str], run: Runner,
             apt_reader: Callable[[list[str]], dict[str, aptview.AptView]], root: Path,
             timings: dict[str, float] | None, with_ram: bool
             ) -> tuple[Sources, list[str], tuple[list[memory.Proc], dict[str, str]] | None]:
    """Fill a Sources bundle; with `with_ram`, also read the processes and the packages owning their programs (the
    third result), so that work overlaps with the rest. `root` is "/" except in tests, which build a root from fixtures.

    The steps that mostly wait (commands, apt's cache) run on a few threads. A step that needs another's result waits
    for it; steps are submitted so that what they wait for is already running. Results are stored, and errors listed,
    in the fixed order of the steps, whatever order the threads finish in. `timings` gets each step's wall seconds."""

    lang = i18n.ui_language(environ)
    names = desktop_files.desktop_names(environ)
    baseline = pkgdb.read_baseline(_rooted(root, pkgdb.BASELINE))
    futures: dict[str, Future] = {}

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
        found = desktop_files.scan_autostart(_rooted(root, "/etc/xdg/autostart"), config / "autostart", names, lang)
        return [replace(item, system_path=_unrooted(root, item.system_path),
                        user_path=_unrooted(root, item.user_path)) for item in found]

    def apt() -> dict[str, aptview.AptView]:
        wanted = sorted(dep("dpkg", {}))  # the keys of Sources.packages, `name:arch` for another architecture
        return apt_reader(wanted) if wanted else {}

    def owners() -> dict[str, str]:
        # Unit files come from listing the unit folders, not from systemctl: that is the slow call. A unit whose
        # fragment is elsewhere (/run, generators) stays unowned.
        found_launchers, found_autostart = dep("launchers", []), dep("autostart", [])
        paths = {l.path for l in found_launchers} | {f"{webapp.LAUNCHER_DIR}/{l.desktop_id}" for l in found_launchers}
        paths |= {i.system_path for i in found_autostart} | set(units.unit_file_paths(root))
        return _owners_of(paths, run) if dep("dpkg", {}) else {}

    def ram_read() -> tuple[list[memory.Proc], dict[str, str]]:
        procs = memory.read_processes(_rooted(root, "/proc"))
        return procs, _exe_owners(procs, run)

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

    def file_sizes() -> dict[str, int]:
        found = dep("launchers", [])
        sizes: dict[str, int] = {}
        for path in {l.appimage for l in found if l.appimage} | {ZALO_APPIMAGE}:
            try:
                sizes[path] = _rooted(root, path).stat().st_size
            except OSError:
                continue
        return sizes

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
        "apt-history": lambda: pkgdb.read_apt_history(_rooted(root, "/var/log/apt")),
        "apt-states": lambda: pkgdb.parse_extended_states(
            _rooted(root, "/var/lib/apt/extended_states").read_text(encoding="utf-8", errors="replace")),
        "launchers": launchers,
        "autostart": autostart,
        "owners": owners,
        "program-files": program_files,
        "catalog": catalog_state,
        "file-sizes": file_sizes,
    }
    if with_ram:
        steps["ram-read"] = ram_read
    with ThreadPoolExecutor(max_workers=WORKERS) as pool:
        for name, read in steps.items():
            futures[name] = pool.submit(_timed, timings, name, read)
        results = {name: future.result() for name, future in futures.items()}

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
                      file_sizes=value("file-sizes", {}), app_center_records=[])
    views = value("apt", {})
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


def _exe_owners(procs: list[memory.Proc], run: Runner) -> dict[str, str]:
    """Package owning each distinct program a process runs, by the path readlink gave."""

    exes = {p.exe for p in procs if p.exe.startswith("/")}
    found = _owners_of(exes, run)
    return {exe: owner for exe in exes if (owner := next((found[s] for s in _spellings(exe) if s in found), ""))}


def scan(*, catalog: Catalog, rules: Rules, home: Path, environ: Mapping[str, str], run: Runner, with_ram: bool,
         apt_reader: Callable[[list[str]], dict[str, aptview.AptView]] = aptview.read_apt_views,
         root: Path = Path("/"), scanned_at: str | None = None, timings: dict[str, float] | None = None) -> Inventory:
    """`rules` may carry a placeholder LockContext: the real one (running kernel, newest kernel, session packages) is
    read here."""

    sources, errors, ram_inputs = _collect(catalog=catalog, home=home, environ=environ, run=run,
                                           apt_reader=apt_reader, root=root, timings=timings, with_ram=with_ram)
    started = time.monotonic()
    context = protected.LockContext(run(["uname", "-r"]).strip(), protected.newest_kernel(sources.packages),
                                    rules.protected.session_metas(desktop_files.desktop_names(environ)))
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
    return Inventory(entries, sources.units, sources.autostart, sources.baseline is not None,
                     aptview.apt_lists_age_hours(_rooted(root, aptview.STAMP), _rooted(root, aptview.LISTS)),
                     scanned_at or datetime.now().astimezone().isoformat(timespec="seconds"), errors)


def _unit_to_dict(unit: Unit) -> dict:
    data = asdict(unit)
    data["since"] = unit.since.isoformat() if unit.since else None
    return data


def _unit_from_dict(data: dict) -> Unit:
    return Unit(**{**data, "since": datetime.fromisoformat(data["since"]) if data.get("since") else None})


def scan_output(inventory: Inventory, updates: "UpdatesView | None", history: list["DayGroup"]) -> str:  # noqa: F821
    if updates is not None or history:
        raise NotImplementedError("updates and history are serialized from Task 10")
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
        },
        "updates": None,
        "history": [],
    }, ensure_ascii=False, separators=(",", ":"))


def parse_scan_output(text: str) -> "tuple[Inventory, UpdatesView | None, list[DayGroup]]":  # noqa: F821
    """Raises ValueError on text that is not a schema 1 scan."""

    try:
        data = json.loads(text)
        if data["schema"] != SCHEMA:
            raise ValueError(f"unknown scan schema {data['schema']!r}")
        body = data["inventory"]
        inventory = Inventory([entry_from_dict(e) for e in body["entries"]], [_unit_from_dict(u) for u in body["units"]],
                              [AutostartItem(**a) for a in body["autostart"]], bool(body["baseline_known"]),
                              body["apt_lists_age_hours"], body["scanned_at"], list(body["errors"]))
    except (KeyError, TypeError) as error:
        raise ValueError(f"not a scan: {error!r}") from error
    return inventory, None, []  # updates and history come with Task 10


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
                     with_ram=args.ram, timings=timings)
    if args.timing:
        for name, seconds in timings.items():
            print(f"{name:16} {seconds:6.2f} s", file=sys.stderr)
        print(f"{'total':16} {time.monotonic() - started:6.2f} s", file=sys.stderr)
    sys.stdout.write(scan_output(inventory, None, []) + "\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
