"""The places one app can be installed from, and which one to recommend (owner 14/12).

An app of the catalog is installed its own way (the developer's apt repository or .deb, an AppImage, Ubuntu's archive,
Flathub, a community build...). The same app can also be on Flathub (the catalog's "flathub" id) or in Ubuntu's archive
(the catalog's "ubuntu" packages). Its page lists every source, the recommended one first and chosen, the others under
it with a one-line reason each; the user picks one, and can switch an installed app to another source.

The order is data, not a list of apps: the developer's own version (or the one CaramOS makes) first; then Ubuntu's
archive when it has the same major version as the newest one and Ubuntu still ships it; then Flathub, verified by the
developer first; then an older Ubuntu version; a community build last. A fact that is not known yet (Flathub not
asked, no version to compare) counts for the catalog's own way: without facts the recommendation is the catalog's
way, as the first-run picker and the Install button of a tile install it.

Each source is an App (the catalog app itself, or catalog.flathub_app / catalog.apt_app of the twin), so the window
installs and removes it as it does those. No GTK here.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, replace

from .catalog import App, Catalog, apt_app, flathub_app, size_words
from .i18n import _, ngettext, prefers_vietnamese

# What a source is, for the order and the reason line.
VENDOR, CARAMOS, UBUNTU, FLATHUB, COMMUNITY, WEBSITE = "vendor", "caramos", "ubuntu", "flathub", "community", "website"
# Where a source sits in the list (lower first): see rank().
_DEVELOPER, _UBUNTU_SAME, _FLATHUB_VERIFIED, _FLATHUB, _UBUNTU_OLDER, _COMMUNITY = range(6)
# The keys of the sources of one app: its catalog way, its Flathub twin, its Ubuntu twin.
OWN, FLATHUB_KEY, UBUNTU_KEY = "app", "flathub", "ubuntu"
KEYS = (OWN, FLATHUB_KEY, UBUNTU_KEY)


@dataclass(frozen=True)
class Source:
    """key: OWN, FLATHUB_KEY or UBUNTU_KEY. kind: VENDOR, CARAMOS, UBUNTU, FLATHUB, COMMUNITY or WEBSITE. app: what
    installs it. own: the catalog's own way. The facts, None while not known: version, size_mb (installed or download
    size), verified (Flathub: the developer verified the app), older (Ubuntu's major version is older than the newest
    one), maintained (Ubuntu still ships it for this release)."""

    key: str
    kind: str
    app: App
    own: bool
    version: str = ""
    size_mb: int = 0
    verified: bool | None = None
    older: bool | None = None
    maintained: bool | None = None


def _kind_of(app: App) -> str:
    source = app.source
    if source == "flathub":
        return FLATHUB
    if source == "ubuntu":
        return UBUNTU
    if source in ("caramos", "caramos-package"):
        return CARAMOS
    if source == "community":
        return COMMUNITY
    if source == "website":
        return WEBSITE
    return VENDOR   # the developer's apt repository, .deb, AppImage, archive, CLI, own Flatpak, Windows app


def flathub_twin(app: App) -> str:
    """The Flathub id the page offers as another source: the catalog's "flathub" id, unless the catalog's own way puts
    the same Flatpak id in place (Notion's own repository): the two cannot be told apart once installed."""

    alias = app.flathub_alias
    if not alias or (app.detect or {}).get("flatpak") == alias:
        return ""
    return alias


def sources_of(app: App) -> list[Source]:
    """The app's sources in the catalog's order (its own way first), without facts. An app CaramOS comes with, or a
    website, has only its own."""

    own = Source(OWN, _kind_of(app), app, True, size_mb=app.size_mb)
    if app.preinstalled or app.method == "web":
        return [own]
    found = [own]
    alias = flathub_twin(app)
    if alias:
        found.append(Source(FLATHUB_KEY, FLATHUB, flathub_app(alias, name=app.name, summary=app.summary_text(),
                                                               size_mb=0, website=app.website), False))
    if app.ubuntu_packages and app.method != "apt":
        found.append(Source(UBUNTU_KEY, UBUNTU, _ubuntu_app(app), False))
    return found


def _ubuntu_app(app: App) -> App:
    """The Ubuntu twin as an App the window installs with pkg-install: its packages, the catalog app's name and icon."""

    twin = apt_app(app.ubuntu_packages[0], name=app.name, summary=app.summary_text(), website=app.website)
    return replace(twin, targets=app.ubuntu_packages, icon=app.icon, icon_name=app.icon_name)


_NUMBER = re.compile(r"\d+")


def major(version: str) -> int | None:
    """The major version of a Debian or upstream version: "4:23.08.5-0ubuntu4" is 23, "v1.4.2" is 1, "" is None."""

    text = version.split(":", 1)[1] if ":" in version.split(".", 1)[0] else version
    found = _NUMBER.search(text)
    return int(found.group()) if found else None


def with_facts(sources: list[Source], *, apt_versions: Mapping[str, str] | None = None,
               flathub_version: str = "", flathub_size: int = 0, flathub_verified: bool | None = None,
               ubuntu_size: int = 0) -> list[Source]:
    """The sources with what is known about them: apt_versions (package: candidate version, from apt's cache; a package
    that is missing there is not shipped any more), and what Flathub says about its twin (version, download size in
    bytes, whether the developer verified it). Ubuntu's version is older when Flathub's major version is newer."""

    out = []
    flathub_major = major(flathub_version)
    for source in sources:
        if source.key == FLATHUB_KEY or (source.own and source.kind == FLATHUB):
            source = replace(source, version=flathub_version or source.version,
                             size_mb=_mb(flathub_size) or source.size_mb,
                             verified=flathub_verified if flathub_verified is not None else source.verified)
        elif source.kind == UBUNTU and apt_versions is not None and source.app.method == "apt":
            version = apt_versions.get(source.app.targets[0], "")
            ubuntu_major = major(version)
            older = (ubuntu_major < flathub_major if ubuntu_major is not None and flathub_major is not None
                     else source.older)
            source = replace(source, version=version, maintained=bool(version), older=older,
                             size_mb=_mb(ubuntu_size) or source.size_mb)
        out.append(source)
    return out


def _mb(size: int) -> int:
    return max(1, round(size / 1_000_000)) if size > 0 else 0


def _place(source: Source) -> int:
    if source.kind in (VENDOR, CARAMOS, WEBSITE):
        return _DEVELOPER
    if source.kind == UBUNTU:
        # Unknown facts count for the catalog's own way: its own Ubuntu package is current and shipped, a twin is not.
        older = source.older if source.older is not None else not source.own
        maintained = source.maintained if source.maintained is not None else True
        return _UBUNTU_SAME if maintained and not older else _UBUNTU_OLDER
    if source.kind == FLATHUB:
        verified = source.verified if source.verified is not None else source.own
        return _FLATHUB_VERIFIED if verified else _FLATHUB
    return _COMMUNITY


def rank(sources: Iterable[Source]) -> list[Source]:
    """The sources in the order the page lists them: the recommended one first. Equal ones keep the catalog's way
    first, then the catalog's order."""

    listed = list(sources)
    return sorted(listed, key=lambda s: (_place(s), not s.own, listed.index(s)))


def recommended(app: App) -> Source:
    """The source to install the app from when nothing more is known (a list restored, a tile's Install)."""

    return rank(sources_of(app))[0]


def installed_sources(sources: Iterable[Source], *, installed_ids: set[str], flatpaks: set[str],
                      debs: set[str]) -> list[Source]:
    """The sources of the app that are installed: its own way (the catalog's detection: installed_ids), its Flathub twin
    (the Flatpak id), its Ubuntu twin (every package)."""

    found = []
    for source in sources:
        if source.own:
            yes = source.app.preinstalled or source.app.id in installed_ids
        elif source.key == FLATHUB_KEY:
            yes = source.app.flatpak_id in flatpaks
        else:
            yes = all(package in debs for package in source.app.targets)
        if yes:
            found.append(source)
    return found


def by_key(sources: Iterable[Source], key: str) -> Source | None:
    return next((source for source in sources if source.key == key), None)


def twin_ids(app: App) -> tuple[str, ...]:
    """The ids a job names the app's sources by: the catalog id, the Flathub twin's id, the Ubuntu twin's package."""

    return tuple(source.app.id for source in sources_of(app))


def app_of_source(catalog: Catalog, *, flatpak_id: str = "", package: str = "") -> tuple[App, str] | None:
    """The catalog app one of whose sources is the Flatpak flatpak_id (its own Flathub app or its Flathub twin), or
    installs package (its own Ubuntu packages or its Ubuntu twin's), with the source's key."""

    for app in catalog.apps.values():
        for source in sources_of(app):
            if flatpak_id and source.app.flatpak_id == flatpak_id:
                return app, source.key
            if package and source.app.method == "apt" and package in source.app.targets:
                return app, source.key
    return None


# Texts ---------------------------------------------------------------------------------------------------------------


def reason(source: Source) -> str:
    """The one line that says what this source is like, without the period."""

    if source.kind == VENDOR:
        return _("The developer's own version, updates itself")
    if source.kind == CARAMOS:
        return _("Made by CaramOS, updated with the system")
    if source.kind == UBUNTU:
        if _place(source) == _UBUNTU_OLDER:
            return _("Ubuntu software archive, an older version")
        return _("Ubuntu software archive, updated with the system")
    if source.kind == FLATHUB:
        if source.verified:
            return _("Flathub, verified by the developer, runs apart from the system")
        if source.verified is False:
            return _("Flathub, runs apart from the system, not made by the developer")
        return _("Flathub, runs apart from the system")
    if source.kind == COMMUNITY:
        return _("Community build, not the developer's")
    return _("Website")


def sentence(source: Source) -> str:
    """The row's line: the reason, then the version and size when known. "Flathub, runs apart from the system. Version
    3.0.21, about 90 MB." """

    text = reason(source) + "."
    size = size_words(source.size_mb, prefers_vietnamese()) if source.size_mb > 0 else ""
    if source.version and size:
        text += " " + _("Version %(version)s, about %(size)s.") % {"version": short_version(source.version),
                                                                    "size": size}
    elif source.version:
        text += " " + _("Version %s.") % short_version(source.version)
    elif size:
        text += " " + _("About %s.") % size
    return text


def short_version(version: str) -> str:
    """A version as people read it: no Debian epoch or revision ("4:23.08.5-0ubuntu4" is 23.08.5)."""

    text = version.split(":", 1)[1] if ":" in version.split(".", 1)[0] else version
    return text.split("-", 1)[0].split("+", 1)[0] or version


def count_hint(count: int) -> str:
    """The source line of a search row for an app with more than one source: "3 sources"."""

    return ngettext("%d source", "%d sources", count) % count if count > 1 else ""
