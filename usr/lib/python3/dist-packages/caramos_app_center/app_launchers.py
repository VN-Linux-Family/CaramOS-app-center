"""Which menu launcher opens one of the catalog's apps: the Open button of its page in Find apps, the Open of the toast
and of the notification that say it is installed (owner check 13/12: the pages of Flathub's and Ubuntu's apps had Open,
the catalog's did not).

The scan of the computer knows best (Installed's entry of the app, its launchers), but it runs a few seconds after an
install; until then these are the launchers the app's kind writes: its Flatpak's, the menu entry of a spec recipe
(caramos-<recipe>.desktop), a website's window, and the .desktop files of its packages. The window keeps the first one
that is there (ui/window.py catalog_launcher). An AppImage of its own (Zalo, CHITUP Office) waits for the scan.
Without GTK.
"""

from __future__ import annotations

import functools
import subprocess
from pathlib import Path

from . import pkgdb, webapp
from .catalog import App

APPLICATIONS = "/usr/share/applications/"


def candidates(app: App, *, arch: str, info_dir: Path = Path("/var/lib/dpkg/info")) -> list[str]:
    """Desktop file ids that may open app, the likeliest first."""

    detect = app.detect or {}
    found: list[str] = []
    flatpak = app.flatpak_id or str(detect.get("flatpak") or "")
    if flatpak:
        found.append(f"{flatpak}.desktop")
    if app.method == "recipe":
        found.append(f"caramos-{app.recipe}.desktop")
    if app.method == "web":
        found.append(webapp.launcher_path(app.id).name)
    for package in dict.fromkeys((*app.apt_packages, str(detect.get("deb") or ""))):
        if package:
            found += [Path(path).name for path in pkgdb.package_files(package, arch, info_dir)
                      if path.startswith(APPLICATIONS) and path.endswith(".desktop") and "/" not in path[len(APPLICATIONS):]]
    # WPS Office keeps its entries in a folder of its own ("desktops") and its postinst copies them into the menu, so
    # dpkg does not know those: the same names come last, and the entry of the whole suite before its single programs.
    for package in dict.fromkeys((*app.apt_packages, str(detect.get("deb") or ""))):
        if package:
            names = [Path(path).name for path in pkgdb.package_files(package, arch, info_dir)
                     if path.endswith(".desktop") and Path(path).parent.name == "desktops"]
            found += sorted(names, key=lambda name: "prometheus" not in name)
    return list(dict.fromkeys(found))


@functools.cache
def dpkg_arch() -> str:
    """The computer's package architecture (amd64): dpkg names a package's file list with it."""

    try:
        return subprocess.run(["dpkg", "--print-architecture"], capture_output=True, text=True, timeout=10,
                              check=False).stdout.strip() or "amd64"
    except (OSError, subprocess.SubprocessError):
        return "amd64"
