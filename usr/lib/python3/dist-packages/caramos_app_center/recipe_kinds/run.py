"""caramos-app-center-recipe <spec.json> install|remove: run a spec recipe (helper.Helper._recipe calls it as root for
an app whose recipe is a spec). The last line of a failed run says why, for the App Center to show.

refresh is for dpkg (debian/postinst): the files of an app installed before, see install.refresh."""

from __future__ import annotations

import os
import sys
import urllib.error
from pathlib import Path

from . import install, latest
from .spec import SpecError, UnknownReleaseError, load
from .system import Context, RecipeError

ACTIONS = {"install": install.install, "remove": install.remove, "refresh": install.refresh}


def main(argv: list[str], ctx: Context | None = None) -> int:
    if len(argv) != 3 or argv[2] not in ACTIONS:
        print(f"usage: {Path(argv[0]).name} <spec.json> install|remove|refresh", file=sys.stderr)
        return 2
    try:
        spec = load(Path(argv[1]))
    except UnknownReleaseError as error:
        print(f"Nothing was changed: {error}.", flush=True)
        return 1
    except SpecError as error:
        print(f"The recipe is broken: {error}", flush=True)
        return 1
    if ctx is None:
        if os.geteuid() != 0:
            print(f"{spec.name} can only be installed or removed as root (through the App Center).", flush=True)
            return 1
        os.umask(0o022)
        ctx = Context()
    action = argv[2]
    try:
        ACTIONS[action](ctx, spec)
    except (RecipeError, latest.ReleaseError, OSError, ValueError, urllib.error.URLError) as error:
        verb = {"install": "installed", "remove": "removed", "refresh": "refreshed"}[action]
        print(f"{spec.name} could not be {verb}: {error}", flush=True)
        return 1
    return 0
