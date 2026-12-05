"""Scan the captured fresh-install files (tests/data/inventory/<edition>/) with the real scan code.

`build_root` lays the captures out as a root folder, `fixture_runner` answers each command from them, and `scan_fixture`
runs `inventory.scan` over both. `python3 tests/inventory_fixture.py FILE` writes the scan to FILE
(`make scan-fixture` does that for tests/data/inventory/cinnamon/scan.json)."""

import json
import re
import shutil
import sys
import tempfile
from pathlib import Path

from caramos_app_center import inventory, protected, units
from caramos_app_center.catalog import load_catalog

DATA = Path(__file__).resolve().parent / "data" / "inventory"
APP_DATA = Path(__file__).resolve().parents[1] / "usr" / "share" / "caramos-app-center"
SCANNED_AT = "2026-12-05T12:00:00+07:00"


def _copy(src: Path, dest: Path) -> None:
    if src.is_dir():
        shutil.copytree(src, dest, dirs_exist_ok=True)


def build_root(edition: Path, root: Path) -> None:
    """Lay the captures out as the folders the scan reads (home is root/home, as the capture script copied it)."""

    _copy(edition / "launchers", root)
    _copy(edition / "autostart", root / "etc/xdg/autostart")
    _copy(edition / "autostart-user", root / "home/.config/autostart")
    for source, target in (("extended_states", "var/lib/apt/extended_states"),
                           ("initial-status.txt", "var/log/installer/initial-status.gz"),
                           ("history.log", "var/log/apt/history.log")):
        if (edition / source).is_file():
            (root / target).parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(edition / source, root / target)
    info = root / "var/lib/dpkg/info"
    info.mkdir(parents=True, exist_ok=True)
    files: dict[str, list[str]] = {}
    for line in (edition / "program-files.txt").read_text().splitlines():
        package, _, path = line.partition("\t")
        files.setdefault(package, []).append(path)
    for package, paths in files.items():
        (info / f"{package}.list").write_text("\n".join(paths) + "\n")
    # systemd loads some units and not others; the unit-files lists name every installed one, and the scan finds the
    # fragment of a not-loaded one in the unit folders.
    for scope, name in (("system", "unit-files.txt"), ("user", "unit-files-user.txt")):
        folder = root / units.UNIT_DIRS[scope][1].lstrip("/")
        folder.mkdir(parents=True, exist_ok=True)
        for unit_name in units.parse_unit_files((edition / name).read_text()):
            (folder / unit_name).touch()
    # The App Center installed Zalo (full) as an AppImage; no package owns it.
    state = root / "var/lib/caramos-ota/zalo-appimage.json"
    state.parent.mkdir(parents=True, exist_ok=True)
    state.write_text(json.dumps({"flavour": "full", "tag": "v26.10.11"}))


def fixture_runner(edition: Path):
    """A Runner that answers each command with the file the capture script wrote for it."""

    owners = [line for line in (edition / "owners.txt").read_text().splitlines() if line]
    facts = (edition / "facts.txt").read_text()
    kernel = re.search(r"^uname -r: (.+)$", facts, re.M).group(1)

    def read(name: str) -> str:
        path = edition / name
        return path.read_text() if path.is_file() else ""

    def run(args: list[str]) -> str:
        if "flatpak" in args:
            action = args[args.index("flatpak") + 1]
            if action == "history":
                return read("flatpak-history.txt")
            return read("flatpak-runtimes.txt" if "--runtime" in args else "flatpak-apps.txt")
        if args[0] == "systemctl":
            user = "--user" in args
            if "show" in args:
                return read("systemctl-user-show.txt" if user else "systemctl-show.txt")
            return read("unit-files-user.txt" if user else "unit-files.txt")
        if args[:2] == ["dpkg-query", "-W"]:
            return read("dpkg-query.txt")
        if args[:2] == ["dpkg-query", "-S"]:
            wanted = set(args[3:])
            return "\n".join(line for line in owners if line.partition(": ")[2] in wanted) + "\n"
        if args == ["uname", "-r"]:
            return kernel + "\n"
        return ""

    return run


def scan_fixture(edition: Path = DATA / "cinnamon", *, run=None, with_ram: bool = False) -> inventory.Inventory:
    """Scan one edition's captures. Paths in the result are the real ones, not those of the temporary root."""

    environ = {"XDG_CURRENT_DESKTOP": "X-Cinnamon", "LANG": "vi_VN.UTF-8"}
    catalog = load_catalog(APP_DATA / "catalog.json", recipe_dir=None)
    rules = inventory.load_rules(APP_DATA, protected.LockContext("", "", ()), "vi")
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        build_root(edition, root)
        return inventory.scan(catalog=catalog, rules=rules, home=root / "home", environ=environ,
                              run=run or fixture_runner(edition), with_ram=with_ram,
                              apt_reader=lambda: {}, root=root, scanned_at=SCANNED_AT)


def main(argv: list[str]) -> int:
    target = Path(argv[1])
    target.write_text(inventory.scan_output(scan_fixture(), None, []) + "\n", encoding="utf-8")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
