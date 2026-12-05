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
from collections.abc import Callable, Mapping
from dataclasses import asdict, dataclass, replace
from datetime import datetime
from pathlib import Path

from . import aptview, desktop_files, detect, flatpak_info, i18n, memory, pkgdb, protected, units, webapp
from .catalog import Catalog, data_dir, load_catalog
from .classify import ZALO_APPIMAGE, Rules, Sources, build_entries, load_rules
from .desktop_files import AutostartItem
from .detect import Runner
from .model import Entry, entry_from_dict, entry_to_dict
from .units import Unit

SCHEMA = 1
FAKE_ENV = "CARAMOS_APP_CENTER_FAKE_INVENTORY"
UPDATE_MODES = ("none", "local", "network")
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


def collect_sources(*, catalog: Catalog, home: Path, environ: Mapping[str, str], run: Runner,
                    apt_reader: Callable[[], dict[str, aptview.AptView]] = aptview.read_apt_views,
                    root: Path = Path("/")) -> tuple[Sources, list[str]]:
    """Fill a Sources bundle. `root` is "/" except in tests, which build a root from fixtures."""

    sources, errors = Sources(), []
    lang = i18n.ui_language(environ)

    def step(name: str, read: Callable[[], None]) -> None:
        try:
            read()
        except Exception:  # a broken source must not stop the scan
            errors.append(name)

    def packages() -> None:
        sources.packages = pkgdb.read_packages(run)
        if not sources.packages:
            raise ValueError("no packages")  # a system always has some

    def states() -> None:
        sources.automatic = pkgdb.parse_extended_states(
            _rooted(root, "/var/lib/apt/extended_states").read_text(encoding="utf-8", errors="replace"))

    def history() -> None:
        sources.apt_events = pkgdb.read_apt_history(_rooted(root, "/var/log/apt"))

    def apt() -> None:
        views = apt_reader()
        sources.apt_origins = {name: view.origin for name, view in views.items()}
        sources.apt_summaries = {name: view.summary for name, view in views.items() if view.summary}

    def launchers() -> None:
        dirs = [d if d.is_relative_to(home) else _rooted(root, d)
                for d in desktop_files.application_dirs(home, environ)]
        found = desktop_files.scan_launchers(dirs, desktop_files.desktop_names(environ), lang)
        sources.launchers = [replace(item, path=_unrooted(root, item.path)) for item in found]

    def autostart() -> None:
        config = Path(environ.get("XDG_CONFIG_HOME") or home / ".config")
        found = desktop_files.scan_autostart(_rooted(root, "/etc/xdg/autostart"), config / "autostart",
                                             desktop_files.desktop_names(environ), lang)
        sources.autostart = [replace(item, system_path=_unrooted(root, item.system_path),
                                     user_path=_unrooted(root, item.user_path)) for item in found]

    def system_units() -> None:
        sources.units += units.read_units("system", run, root)

    def user_units() -> None:
        sources.units += units.read_units("user", run, root)

    def flatpak() -> None:
        sources.flatpaks = flatpak_info.read_flatpaks(run)

    def flatpak_history() -> None:
        sources.flatpak_events = flatpak_info.read_history(run)

    for name, read in (("dpkg", packages), ("apt-states", states), ("apt-history", history), ("apt", apt),
                       ("launchers", launchers), ("autostart", autostart), ("units-system", system_units),
                       ("units-user", user_units), ("flatpak", flatpak), ("flatpak-history", flatpak_history)):
        step(name, read)
    sources.units = [replace(u, fragment=_unrooted(root, u.fragment)) for u in sources.units]
    sources.baseline = pkgdb.read_baseline(_rooted(root, pkgdb.BASELINE))

    def owners() -> None:
        paths = {l.path for l in sources.launchers} | {f"{webapp.LAUNCHER_DIR}/{l.desktop_id}"
                                                       for l in sources.launchers}
        paths |= {i.system_path for i in sources.autostart} | {u.fragment for u in sources.units}
        sources.owners = _owners_of(paths, run) if sources.packages else {}

    def program_files() -> None:
        info = _rooted(root, "/var/lib/dpkg/info")
        for key, package in sources.packages.items():
            outside = (key not in sources.baseline if sources.baseline is not None else key not in sources.automatic)
            files = pkgdb.program_files(pkgdb.package_files(package.name, package.arch, info)) if outside else []
            if files:
                sources.program_files[key] = files

    def catalog_state() -> None:
        zalo_path = _rooted(root, detect.ZALO_STATE_FILE)
        sources.zalo_state, sources.zalo_state_mtime = _read_zalo_state(zalo_path)
        flatpak_ids = {ref.app_id for ref in sources.flatpaks if ref.kind == "app"}
        debs = {package.name for package in sources.packages.values()}
        web_dir = _rooted(root, webapp.LAUNCHER_DIR)
        sources.catalog_installed = {app.id for app in catalog.apps.values()
                                     if detect.is_installed(app, flatpak_ids, debs, detect.zalo_flavour(zalo_path),
                                                            web_dir)}
        for app in catalog.apps.values():
            path = webapp.launcher_path(app.id, web_dir)
            if app.method == "web" and webapp.is_launcher_of(path, app.id):
                sources.web_launchers[app.id] = _unrooted(root, str(path))

    def file_sizes() -> None:
        for path in {l.appimage for l in sources.launchers if l.appimage} | {ZALO_APPIMAGE}:
            try:
                sources.file_sizes[path] = _rooted(root, path).stat().st_size
            except OSError:
                continue

    step("owners", owners)
    step("program-files", program_files)
    step("catalog", catalog_state)
    step("file-sizes", file_sizes)
    return sources, errors


def _exe_owners(procs: list[memory.Proc], run: Runner) -> dict[str, str]:
    """Package owning each distinct program a process runs, by the path readlink gave."""

    exes = {p.exe for p in procs if p.exe.startswith("/")}
    found = _owners_of(exes, run)
    return {exe: owner for exe in exes if (owner := next((found[s] for s in _spellings(exe) if s in found), ""))}


def scan(*, catalog: Catalog, rules: Rules, home: Path, environ: Mapping[str, str], run: Runner, with_ram: bool,
         apt_reader: Callable[[], dict[str, aptview.AptView]] = aptview.read_apt_views,
         root: Path = Path("/"), scanned_at: str | None = None) -> Inventory:
    """`rules` may carry a placeholder LockContext: the real one (running kernel, newest kernel, session packages) is
    read here."""

    sources, errors = collect_sources(catalog=catalog, home=home, environ=environ, run=run, apt_reader=apt_reader,
                                      root=root)
    context = protected.LockContext(run(["uname", "-r"]).strip(), protected.newest_kernel(sources.packages),
                                    rules.protected.session_metas(desktop_files.desktop_names(environ)))
    entries = build_entries(sources, catalog, replace(rules, lock_context=context))
    if with_ram:
        try:
            procs = memory.read_processes(_rooted(root, "/proc"))
            ram = memory.ram_by_entry(entries, sources.units, procs, _exe_owners(procs, run),
                                      cgroup_root=_rooted(root, units.CGROUP_ROOT))
            entries = [replace(e, ram_bytes=ram[e.id]) if e.id in ram else e for e in entries]
        except Exception:
            errors.append("ram")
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
         apt_reader: Callable[..., dict[str, aptview.AptView]] = aptview.read_apt_views) -> int:
    parser = argparse.ArgumentParser(prog="caramos_app_center.inventory", description=__doc__.splitlines()[0])
    parser.add_argument("--ram", action="store_true", help="measure the memory each entry uses")
    parser.add_argument("--updates", choices=UPDATE_MODES, default="none")
    parser.add_argument("--fixture", type=Path, help="print this file instead of scanning")
    parser.add_argument("--apt-sizes", nargs="+", metavar="NAME", help="print only {name: download bytes}")
    args = parser.parse_args(argv)
    if args.fixture:
        sys.stdout.write(args.fixture.read_text(encoding="utf-8").strip() + "\n")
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
    inventory = scan(catalog=catalog, rules=rules, home=Path.home(), environ=environ, run=_run_any,
                     with_ram=args.ram)
    sys.stdout.write(scan_output(inventory, None, []) + "\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
