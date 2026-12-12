"""Newer versions of the apps that spec recipes download themselves (recipe_kinds: a vendor-deb, appimage, archive or
cli recipe whose spec reads a version, or an npm package). apt and Flatpak find the updates of the other kinds.

The install wrote the version it installed in its state file (/var/lib/caramos-app-center/recipes/<recipe>.json); the
developer's server says which version is the newest (recipe_kinds.latest, GET and HEAD only). A newer one is a row of the
Updates page whose button runs the recipe's install again (recipe-reinstall), which installs the newest version.

The answers are kept in the updates cache under "recipes": {recipe: {"checked", "version", "bytes"}}. Each app's
server is asked at most once every CHECK_INTERVAL, whatever it answered (GitHub allows 60 requests an hour per address,
and a school lab shares one), and the sidebar count (`--updates local`) never asks.
"""

from __future__ import annotations

import json
from collections.abc import Callable, Iterable, Mapping
from pathlib import Path

from . import updates
from .catalog import Catalog
from .model import UpdateInfo
from .recipe_kinds import latest
from .recipe_kinds.spec import SPEC_DIR, STATE_DIR, Spec, SpecError, load_recipe

CHECK_INTERVAL = 6 * 3600
CACHE_KEY = "recipes"
SOURCE = "recipe"


def installed_version(spec: Spec, packages: Mapping[str, str], state_dir: Path = STATE_DIR) -> str:
    """The version on the computer: a vendor-deb's package version (the app may have updated itself, LM Studio does),
    otherwise what the last install wrote in its state file."""

    if spec.kind == "vendor-deb":
        return packages.get(spec.package, "")
    try:
        data = json.loads((state_dir / f"{spec.recipe}.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return ""
    version = data.get("version") if isinstance(data, dict) else ""
    return version if isinstance(version, str) else ""


def checked_apps(catalog: Catalog, installed: Iterable[str], spec_dir: Path = SPEC_DIR) -> list[tuple[str, Spec]]:
    """(catalog id, spec) of the installed catalog apps whose recipe is a spec that finds its own updates."""

    found = []
    for app_id in sorted(set(installed)):
        app = catalog.apps.get(app_id)
        if app is None or app.method != "recipe":
            continue
        try:
            spec = load_recipe(app.recipe, spec_dir)
        except SpecError:
            continue
        if spec is not None and spec.checks_updates:
            found.append((app_id, spec))
    return found


def _info(current: str, entry: object) -> UpdateInfo | None:
    if not isinstance(entry, Mapping):
        return None
    newest = entry.get("version")
    if not current or not isinstance(newest, str) or not newest or not updates.version_newer(current, newest):
        return None
    size = entry.get("bytes")
    return UpdateInfo(current, newest, size if isinstance(size, int) and size > 0 else 0, SOURCE)


def recipes_cached(catalog: Catalog, installed: Iterable[str], cache_file: Path, *, packages: Mapping[str, str],
                   spec_dir: Path = SPEC_DIR, state_dir: Path = STATE_DIR) -> dict[str, UpdateInfo]:
    """catalog id -> its update, from the answers kept; never asks the network. packages: installed package -> its
    version."""

    cached = updates._section(cache_file, CACHE_KEY)
    found = {}
    for app_id, spec in checked_apps(catalog, installed, spec_dir):
        info = _info(installed_version(spec, packages, state_dir), cached.get(spec.recipe))
        if info is not None:
            found[app_id] = info
    return found


def newest_release(spec: Spec, fetch: latest.Fetcher) -> latest.Release:
    if spec.npm is not None:
        return latest.newest_npm(spec.npm, fetch)
    assert spec.download is not None
    return latest.newest(spec.download, fetch)


def recipes_update(catalog: Catalog, installed: Iterable[str], cache_file: Path, now: float, *,
                   packages: Mapping[str, str], fetch: latest.Fetcher | None = None, spec_dir: Path = SPEC_DIR, state_dir: Path = STATE_DIR,
                   newest: Callable[[Spec, latest.Fetcher], latest.Release] = newest_release
                   ) -> tuple[dict[str, UpdateInfo], bool]:
    """(catalog id -> its update, whether a server could not be asked). An app asked less than CHECK_INTERVAL ago keeps
    its kept answer; a failed question keeps the old answer and counts as asked."""

    apps = checked_apps(catalog, installed, spec_dir)
    cached = dict(updates._section(cache_file, CACHE_KEY))
    failed = False
    changed = False
    for _app_id, spec in apps:
        entry = cached.get(spec.recipe)
        entry = dict(entry) if isinstance(entry, Mapping) else {}
        checked = entry.get("checked")
        if isinstance(checked, (int, float)) and not isinstance(checked, bool) and 0 <= now - checked < CHECK_INTERVAL:
            continue
        try:
            release = newest(spec, fetch or latest.UrllibFetcher())
            entry |= {"version": release.version, "bytes": release.size}
        except Exception:  # offline, a server that changed: the old answer stays
            failed = True
        entry["checked"] = now
        cached[spec.recipe] = entry
        changed = True
    if changed:
        updates._write_cache(cache_file, CACHE_KEY, cached)
    found = {}
    for app_id, spec in apps:
        info = _info(installed_version(spec, packages, state_dir), cached.get(spec.recipe))
        if info is not None:
            found[app_id] = info
    return found, failed
