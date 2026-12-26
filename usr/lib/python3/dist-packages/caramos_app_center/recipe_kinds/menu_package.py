"""A small package that puts an app without a menu entry of its own in the menu (a spec's menu_entry: Tailscale).

The Start menu's "Uninstall" (Linux Mint's mint-remove-application, on every CaramOS) asks dpkg whose the entry is. An entry
that no package owns only goes from the menu, and the app stays with its service. Here the entry belongs to
caramos-<recipe>, which depends on the app's packages, and those are marked automatic: Mint's program lists and removes them
all. The prerm then clears the repository and its key. The entry is in /usr/share/applications: Cinnamon does not see
/usr/local/share/applications when that folder came after the login."""

from __future__ import annotations

import hashlib
import os
from pathlib import Path

from .spec import SPEC_DIR, Spec
from .system import Context, RecipeError, write_file

RUNNER = "/usr/lib/caramos-app-center/caramos-app-center-recipe"


def package_name(spec: Spec) -> str:
    return f"caramos-{spec.recipe}"


def build(ctx: Context, spec: Spec, directory: Path) -> Path:
    """The .deb, in directory. Its version changes with the entry."""

    name = package_name(spec)
    version = f"1.0+{hashlib.sha256(spec.menu_entry.encode()).hexdigest()[:8]}"
    root = directory / name
    write_file(root / spec.launcher_path.relative_to("/"), spec.menu_entry)
    write_file(root / "DEBIAN/control",
               f"Package: {name}\nVersion: {version}\nArchitecture: all\n"
               "Maintainer: Vietnam Linux Family <developer@vietnamlinuxfamily.net>\n"
               f"Depends: {', '.join(spec.packages)}\nSection: admin\nPriority: optional\n"
               f"Description: {spec.name} in the menu, set up by the CaramOS App Center\n"
               f" Removing this package also removes {spec.name} when nothing else needs it.\n")
    write_file(root / "DEBIAN/prerm",
               "#!/bin/sh\nset -e\n"
               f"# The app goes: its repository and key too, also when it is removed outside the App Center.\n"
               f"if [ \"$1\" = remove ] && [ -x {RUNNER} ]; then\n    {RUNNER} {SPEC_DIR / f'{spec.recipe}.json'} forget || true\nfi\n",
               0o755)
    for folder in (root, *(path for path in root.rglob("*") if path.is_dir())):
        os.chmod(folder, 0o755)
    deb = directory / f"{name}.deb"
    if ctx.run(["dpkg-deb", "--root-owner-group", "--build", str(root), str(deb)], capture=True).returncode != 0:
        raise RecipeError(f"the menu entry of {spec.name} could not be packed")
    # apt reads the file as its own user (_apt).
    os.chmod(directory, 0o755)
    os.chmod(deb, 0o644)
    return deb
