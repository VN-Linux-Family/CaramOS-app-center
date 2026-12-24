"""Which apps of the catalog cannot be installed on this computer at all, known before a password is asked for.

An app is in the catalog of every CaramOS, but its packages may not be in the software sources of this one: Ubuntu dropped
them from the newer release, or CaramOS's own archive does not have them for it yet. apt's cache says so without root.
Also an app whose recipe has no address for this computer's Ubuntu release (recipe_kinds.spec.UnknownReleaseError).

When in doubt the Install button stays. The answer is only as good as apt's lists, and the helper reads them again before
it installs. So nothing is said without Ubuntu's lists (a computer just installed) or with lists older than MAX_AGE_HOURS,
nothing about an app of CaramOS's archive without the list of that archive, and nothing at all on CaramOS 1.x
(can_lack_apps()).

apt's cache takes a while to open and holds Python's lock meanwhile, so the window asks a child process (ask()).
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from collections.abc import Callable, Collection, Iterable, Mapping
from pathlib import Path

from . import sources, ubuntu
from .aptview import CARAMOS_ORIGIN, apt_lists_age_hours
from .catalog import SPEC_SUBDIR, App, Catalog, CatalogError, data_dir, load_catalog

# Why: the packages are not in the sources of this release; CaramOS's archive has not got them for it yet; the App
# Center does not know the address for it.
ARCHIVE, CARAMOS, RELEASE = "archive", "caramos", "release"
MAX_AGE_HOURS = 7 * 24
TIMEOUT = 60
# (the app's id, the key of its source) -> why
Unavailable = Mapping[tuple[str, str], str]
# (needs, ours) -> the needs ("name" or "name>=version") that apt cannot install; None when its lists cannot tell.
# ours: the needs that come from CaramOS's own archive.
Missing = Callable[[Iterable[str], Collection[str]], "set[str] | None"]
# The release the catalog is made for: every app of it installs there.
CATALOG_RELEASE = "noble"


def can_lack_apps() -> bool:
    """Whether it is worth asking on this computer. Not on CaramOS 1.x: a package that apt does not name there means lists
    that are missing or old, and asking costs a weak computer time and 100 MB while the window opens. Not on a computer
    that does not name its release either."""

    return ubuntu.codename() not in ("", CATALOG_RELEASE)


def missing_packages(needs: Iterable[str], ours: Collection[str] = ()) -> set[str] | None:
    age = apt_lists_age_hours()
    if age is None or age > MAX_AGE_HOURS:
        return None
    try:
        import apt_pkg

        apt_pkg.init()
        cache = apt_pkg.Cache(None)
        depcache = apt_pkg.DepCache(cache)
    except Exception as error:  # ImportError, apt_pkg.Error, SystemError
        print(f"caramos-app-center: apt's cache: {error}", file=sys.stderr)
        return None
    release = ubuntu.codename()
    if not any(file.origin == "Ubuntu" and file.archive == release and file.component == "universe"
               for file in cache.file_list):
        return None
    # Launchpad did not answer, or apt is reading its lists right now and Ubuntu's came first.
    if not any(file.origin == CARAMOS_ORIGIN and file.archive == release for file in cache.file_list):
        needs = [need for need in needs if need not in ours]

    def there(need: str) -> bool:
        name, _sep, minimum = need.partition(">=")
        if name not in cache:
            return False
        package = cache[name]
        if minimum:
            # Any version of a source, not the candidate: Veyon 4.7's pin hides 4.11, and installing 4.11 lifts the pin.
            return any(apt_pkg.version_compare(version.ver_str, minimum) >= 0
                       and any(not file.not_source for file, _index in version.file_list)
                       for version in package.version_list)
        return depcache.get_candidate_ver(package) is not None or bool(package.provides_list)

    return {need for need in needs if not there(need)}


def _knows_address(app: App, spec_dir: Path) -> bool:
    from .recipe_kinds.spec import SpecError, UnknownReleaseError, load_recipe

    try:
        load_recipe(app.recipe, spec_dir)
    except UnknownReleaseError:
        return False
    except SpecError:   # broken: the helper says how
        return True
    return True


def unavailable(catalog: Catalog, spec_dir: Path, missing: Missing = missing_packages) -> dict[tuple[str, str], str]:
    needs: dict[tuple[str, str], tuple[str, ...]] = {}
    ours: set[str] = set()
    found: dict[tuple[str, str], str] = {}
    for app in catalog.apps.values():
        for source in sources.sources_of(app):
            key, packages = (app.id, source.key), source.app.apt_packages or source.app.needs_apt
            if packages:
                needs[key] = packages
                if source.own and app.source == "caramos-package":
                    ours.update(packages)
            if source.own and app.recipe and not _knows_address(app, spec_dir):
                found[key] = RELEASE
    gone = missing(sorted({need for packages in needs.values() for need in packages}), ours)
    for key, packages in needs.items():
        if gone and set(packages) & gone:
            own = key[1] == sources.OWN
            found[key] = CARAMOS if own and catalog.app(key[0]).source == "caramos-package" else ARCHIVE
    return found


def ask() -> dict[tuple[str, str], str]:
    """unavailable() of this computer, from a child process; nothing when it cannot say. Blocking: for a thread."""

    if os.environ.get("CARAMOS_APP_CENTER_FAKE_HELPER"):   # make run: nothing of this computer counts
        return {}
    try:
        done = subprocess.run([sys.executable, "-m", "caramos_app_center.availability"], capture_output=True, text=True,
                              timeout=TIMEOUT, check=True, stdin=subprocess.DEVNULL)
        return {(app_id, key): why for app_id, key, why in json.loads(done.stdout)}
    except (OSError, ValueError, subprocess.SubprocessError) as error:
        print(f"caramos-app-center: which apps can be installed: {error}", file=sys.stderr)
        return {}


def main() -> int:
    data = data_dir()
    try:
        catalog = load_catalog(data / "catalog.json", recipe_dir=None)
    except CatalogError as error:
        print(error, file=sys.stderr)
        return 1
    found = unavailable(catalog, data / "recipes" / SPEC_SUBDIR)
    print(json.dumps([[app_id, key, why] for (app_id, key), why in found.items()]))
    return 0


if __name__ == "__main__":
    sys.exit(main())
