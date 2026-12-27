"""The App Center catalog: which apps are offered, how each one is installed and the first-run steps.

The catalog is a root-owned JSON file shipped in the package. The privileged helper only accepts app
IDs and looks up how to install them here, so nothing a user can edit decides what runs as root.
Display text carries Vietnamese and English ({"vi": ..., "en": ...}); the session language picks one.
"""

from __future__ import annotations

import json
import os
import re
import urllib.parse
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

from . import ubuntu
from .i18n import prefers_vietnamese
from .webapp import HOST_RE, is_allowed

DATA_DIR = Path("/usr/share/caramos-app-center")
# The App Center only suggests basic apps; everything else is on the VNLF app site. from=caramos tells the site that the
# visitor runs CaramOS (its "Cài trên CaramOS" buttons open caramos-app:// install links, links.py).
MORE_APPS_URL = "https://apps.vietnamlinuxfamily.net/browse"
MORE_APPS_FROM = "caramos"
CATALOG_FILE = DATA_DIR / "catalog.json"
RECIPE_DIR = DATA_DIR / "recipes"
ICON_DIR = DATA_DIR / "icons"

ID_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,40}$")
FLATPAK_RE = re.compile(r"^[A-Za-z][A-Za-z0-9_-]*(\.[A-Za-z0-9_-]+){2,}$")
DEB_RE = re.compile(r"^[a-z0-9][a-z0-9+.-]+$")
NEED_RE = re.compile(r"^[a-z0-9][a-z0-9+.-]+(>=[0-9][A-Za-z0-9.+:~-]*)?$")
METHODS = ("flatpak", "recipe", "apt", "preinstalled", "web")
CHOICES = ("single", "multi")
# What a recipe installs ("source" in catalog.json; the "Nguồn cài" label of ui/common.py source_label): the
# developer's apt repository, .deb, AppImage or archive (.tar.gz), a command-line tool, the developer's own Flatpak
# repository (not Flathub), the developer's Windows app through Wine, a package of Ubuntu's archive, or a package of the
# CaramOS PPA.
RECIPE_SOURCES = ("vendor-apt", "vendor-deb", "vendor-appimage", "vendor-archive", "cli", "vendor-flatpak", "wine",
                  "ubuntu", "caramos-package")
BADGES = ("recommended", "popular")
# deb: the package is installed. zalo_flavour: Zalo's state file says this build. file / not_file: a file a recipe
# writes is there / is not (Veyon 4.7's apt pin), for the two versions of one set of packages (Veyon 4.11 and 4.7).
# Several of deb, file and not_file must all hold. appimage: the vendor's AppImage a recipe puts under /opt is there.
# flatpak: a Flatpak app of this id is installed (a vendor-flatpak recipe installs it from the developer's repository).
DETECT_KEYS = ("deb", "zalo_flavour", "file", "not_file", "appimage", "flatpak")
# A recipe is a script in RECIPE_DIR, or a spec in RECIPE_DIR/specs that caramos-app-center-recipe runs
# (recipe_kinds, docs/recipes.md).
SPEC_SUBDIR = "specs"
WEB_KEYS = ("url", "hosts", "block_ads", "open")
# Where a website opens: in a window of its own (webview.py), or in the user's web browser for sites whose terms do not
# allow a window of ours (Polypad's).
WEB_OPEN = ("window", "browser")


class CatalogError(ValueError):
    """Raised when the catalog file is malformed."""


def localized(value: object, environ: Mapping[str, str] | None = None) -> str:
    """Pick the session language from a {"vi": ..., "en": ...} text."""

    if isinstance(value, str):
        return value
    if not isinstance(value, Mapping):
        return ""
    key = "vi" if prefers_vietnamese(environ) else "en"
    return str(value.get(key) or value.get("en") or value.get("vi") or "")


def localized_list(value: object, environ: Mapping[str, str] | None = None) -> list[str]:
    if not isinstance(value, Mapping):
        return []
    key = "vi" if prefers_vietnamese(environ) else "en"
    items = value.get(key) or value.get("en") or []
    return [str(item) for item in items]


@dataclass(frozen=True)
class InstallWarning:
    """What to know before installing an app that CaramOS has not tried, or that changes more than its own files (the
    digital signature tools): the App Center asks Cancel / Learn more / Install before it installs one (ui/warning.py).
    learn_more: the page that explains it, in each language."""

    heading: Mapping[str, str]
    body: Mapping[str, str]
    points: Mapping[str, list[str]]
    learn_more: Mapping[str, str]

    def heading_text(self, environ: Mapping[str, str] | None = None) -> str:
        return localized(self.heading, environ)

    def body_text(self, environ: Mapping[str, str] | None = None) -> str:
        return localized(self.body, environ)

    def points_list(self, environ: Mapping[str, str] | None = None) -> list[str]:
        return localized_list(self.points, environ)

    def learn_more_url(self, environ: Mapping[str, str] | None = None) -> str:
        return localized(self.learn_more, environ)


@dataclass(frozen=True)
class StepLink:
    """A page about a step, linked under its description instead of the VNLF app site's category (the digital
    signature step links to the CaramOS page about digital signatures)."""

    url: Mapping[str, str]
    label: Mapping[str, str]

    def url_text(self, environ: Mapping[str, str] | None = None) -> str:
        return localized(self.url, environ)

    def label_text(self, environ: Mapping[str, str] | None = None) -> str:
        return localized(self.label, environ)


@dataclass(frozen=True)
class App:
    id: str
    name: str
    category: str
    method: str
    targets: tuple[str, ...]
    summary: Mapping[str, str]
    pros: Mapping[str, list[str]]
    cons: Mapping[str, list[str]]
    size_mb: int
    website: str = ""
    icon: str = ""
    icon_name: str = ""
    badge: str = ""
    detect: Mapping[str, str] | None = None
    # A recipe that installs a Linux build made by the community rather than by the app's developer.
    community: bool = False
    # An apt package that CaramOS makes, from its package archive (the PPA every CaramOS has), not Ubuntu's.
    caramos: bool = False
    # An apt package installed without the packages it only recommends ("recommends": false). Linux Mint installs
    # them, and Pinyin's would add a dictionary manager built on Qt WebEngine: 59 packages and 105 MB instead of 17
    # and 37 MB.
    recommends: bool = True
    # A website in its own window (webapp.py): the hosts whose pages stay in the window, and whether the ad and
    # tracker servers are blocked there.
    web_hosts: tuple[str, ...] = ()
    block_ads: bool = False
    web_window: bool = True
    # The same app's Flathub id, for an app the App Center installs another way (Ubuntu's VLC, Google's Chrome): its
    # page offers it as another source (sources.py), and an install link for that id opens this app's page (links.py).
    flathub_alias: str = ""
    # Asked before every install the user starts (ticking it in the picker, an Install button).
    warning: InstallWarning | None = None
    # What removing it means, when that is not "it goes away" (Veyon 4.7: the computer goes back to the newer Veyon).
    remove_note: Mapping[str, str] | None = None
    # What a recipe installs (RECIPE_SOURCES): the developer's apt repository, .deb, AppImage or archive, a
    # command-line tool, the developer's Windows app through Wine (LINE), or a package of Ubuntu's archive (Veyon 4.7)
    # or of the CaramOS PPA (Veyon 4.11). Empty for a community build.
    recipe_source: str = ""
    # Words people search with that its name and summary do not say ("quản lý học sinh" for Veyon), per language.
    keywords: Mapping[str, tuple[str, ...]] | None = None
    # Ubuntu packages this app stands for: search does not offer them from Ubuntu's archive next to it (Veyon Master
    # from Ubuntu would replace the Veyon the App Center installs).
    archive_packages: tuple[str, ...] = ()
    # The same app in Ubuntu's archive, for an app the App Center installs another way (GIMP from Flathub): its page
    # offers it as another source (sources.py), and search does not list it again.
    ubuntu_packages: tuple[str, ...] = ()
    # Why the app keeps its own way when the source rule (sources.py) would recommend another one, per language: its
    # page then recommends its own way too, whatever Flathub and apt say (tests/test_source_rule.py).
    keep_source: Mapping[str, str] | None = None
    # What a recipe installs from the computer's own software sources ("name" or "name>=version"): without it there,
    # the app has no Install button (availability.py). An apt app's own packages count without being named here.
    needs_apt: tuple[str, ...] = ()

    def remove_note_text(self, environ: Mapping[str, str] | None = None) -> str:
        return localized(self.remove_note, environ) if self.remove_note else ""

    @property
    def source(self) -> str:
        """Where the app comes from, as its card and tile say: flathub, ubuntu, caramos, caramos-package, website,
        community or one of RECIPE_SOURCES."""

        if self.method == "recipe":
            return "community" if self.community else self.recipe_source
        if self.method == "apt" and self.caramos:
            return "caramos-package"
        return {"flatpak": "flathub", "apt": "ubuntu", "preinstalled": "caramos", "web": "website"}[self.method]

    @property
    def flatpak_id(self) -> str:
        return self.targets[0] if self.method == "flatpak" else ""

    @property
    def recipe(self) -> str:
        return self.targets[0] if self.method == "recipe" else ""

    @property
    def apt_packages(self) -> tuple[str, ...]:
        return self.targets if self.method == "apt" else ()

    @property
    def preinstalled(self) -> bool:
        return self.method == "preinstalled"

    @property
    def web_url(self) -> str:
        return self.targets[0] if self.method == "web" else ""

    def summary_text(self, environ: Mapping[str, str] | None = None) -> str:
        return localized(self.summary, environ)

    def pros_list(self, environ: Mapping[str, str] | None = None) -> list[str]:
        return localized_list(self.pros, environ)

    def cons_list(self, environ: Mapping[str, str] | None = None) -> list[str]:
        return localized_list(self.cons, environ)

    def icon_path(self, icon_dir: Path = ICON_DIR) -> Path | None:
        return icon_dir / self.icon if self.icon else None


@dataclass(frozen=True)
class Step:
    id: str
    title: Mapping[str, str]
    choice: str
    allow_none: bool
    apps: tuple[str, ...]
    default: tuple[str, ...]
    # Category slug on the VNLF app site for the step, e.g. "office".
    web_category: str = ""
    # A page about the step, linked in its group.
    link: StepLink | None = None


@dataclass(frozen=True)
class Category:
    id: str
    title: Mapping[str, str]
    icon: str


@dataclass(frozen=True)
class Catalog:
    apps: dict[str, App]
    steps: tuple[Step, ...]
    categories: tuple[Category, ...]

    def app(self, app_id: str) -> App:
        return self.apps[app_id]

    def app_for_flathub_id(self, flathub_id: str) -> App | None:
        """The catalog's app for a Flathub id: the one installed from Flathub under it, or the one that names it as
        the same app it installs another way."""

        if not flathub_id:
            return None
        for app in self.apps.values():
            if flathub_id in (app.flatpak_id, app.flathub_alias):
                return app
        return None

    def app_for_site(self, flatpak_id: str, slug: str, app_center_id: str = "") -> App | None:
        """The catalog's app for an app of the VNLF apps site: by its Flathub id (or alias) when it has one, else by
        the catalog id the site names for it (app_center_id: the site's Zalo for Linux is zalo-full), else by its slug
        when that is a catalog id (the site's CHITUP Office, an AppImage, has no Flathub id and the slug
        chitup-office). A Flathub id the catalog does not know is another app, whatever the slug."""

        if flatpak_id:
            return self.app_for_flathub_id(flatpak_id)
        return self.apps.get(app_center_id) or self.apps.get(slug)

    def apps_in(self, category: str) -> list[App]:
        return [app for app in self.apps.values() if app.category == category]


def _require(condition: bool, message: str) -> None:
    if not condition:
        raise CatalogError(message)


def _bilingual(raw: Mapping[str, object], key: str, where: str, *, is_list: bool = False) -> dict:
    value = raw.get(key)
    _require(isinstance(value, Mapping), f"{where}: {key} must have vi and en")
    for language in ("vi", "en"):
        item = value.get(language)
        if is_list:
            _require(isinstance(item, list) and item and all(isinstance(x, str) and x.strip() for x in item),
                     f"{where}: {key}.{language} must be a non-empty list of text")
        else:
            _require(isinstance(item, str) and bool(item.strip()), f"{where}: {key}.{language} is empty")
    return dict(value)


def _is_https_url(url: object) -> bool:
    if not isinstance(url, str) or any(char.isspace() for char in url):
        return False
    parts = urllib.parse.urlsplit(url)
    return parts.scheme == "https" and bool(parts.hostname) and not parts.username and not parts.password


def size_words(mb: int, vietnamese: bool) -> str:
    """An app's size as its page says it: "185 MB", "1,6 GB" in Vietnamese, "1.6 GB" in English (plan.format_size)."""

    if mb < 1000:
        return f"{mb} MB"
    text = f"{mb / 1000:.1f}".removesuffix(".0")
    return f"{text.replace('.', ',') if vietnamese else text} GB"


def _sized(value: dict, size: int) -> dict:
    """The texts of an app with "{size}" said as its page says its size (owner check 13/12: Seafile's page said 185 MB
    and its downsides 190 MB): the size is written in one place, size_mb."""

    def fill(text: str, language: str) -> str:
        return text.replace("{size}", size_words(size, language == "vi"))

    return {language: [fill(text, language) for text in item] if isinstance(item, list) else fill(item, language)
            for language, item in value.items()}


def _bilingual_urls(raw: Mapping[str, object], key: str, where: str) -> dict:
    value = _bilingual(raw, key, where)
    for language in ("vi", "en"):
        _require(_is_https_url(value[language]), f"{where}: {key}.{language} must be an https address")
    return value


def _parse_warning(raw: object, where: str) -> InstallWarning:
    keys = {"heading", "body", "points", "learn_more"}
    _require(isinstance(raw, Mapping) and set(raw) == keys, f"{where}: warning needs exactly {', '.join(sorted(keys))}")
    where = f"{where} warning"
    return InstallWarning(heading=_bilingual(raw, "heading", where), body=_bilingual(raw, "body", where),
                          points=_bilingual(raw, "points", where, is_list=True),
                          learn_more=_bilingual_urls(raw, "learn_more", where))


def _parse_step_link(raw: object, where: str) -> StepLink:
    _require(isinstance(raw, Mapping) and set(raw) == {"url", "label"}, f"{where}: link needs exactly url and label")
    return StepLink(url=_bilingual_urls(raw, "url", f"{where} link"), label=_bilingual(raw, "label", f"{where} link"))


def _parse_app(raw: Mapping[str, object], recipe_dir: Path | None) -> App:
    app_id = str(raw.get("id", ""))
    where = f"app {app_id or '?'}"
    _require(bool(ID_RE.fullmatch(app_id)), f"{where}: invalid id")
    install = raw.get("install")
    _require(isinstance(install, Mapping) and len(install) == 1 and next(iter(install)) in METHODS,
             f"{where}: install needs exactly one of {', '.join(METHODS)}")
    method, value = next(iter(install.items()))
    if method == "flatpak":
        _require(isinstance(value, str) and bool(FLATPAK_RE.fullmatch(value)), f"{where}: invalid flatpak id")
        targets = (value,)
    elif method == "recipe":
        _require(isinstance(value, str) and bool(ID_RE.fullmatch(value)), f"{where}: invalid recipe name")
        if recipe_dir is not None:
            recipe = recipe_dir / value
            spec = recipe_dir / SPEC_SUBDIR / f"{value}.json"
            script = recipe.is_file() and os.access(recipe, os.X_OK)
            _require(script or spec.is_file(), f"{where}: recipe {recipe} is not executable and has no spec {spec}")
            _require(not (script and spec.is_file()), f"{where}: recipe {value} is both a script and a spec")
        targets = (value,)
    elif method == "apt":
        _require(isinstance(value, list) and value and all(isinstance(p, str) and DEB_RE.fullmatch(p) for p in value),
                 f"{where}: apt needs package names")
        targets = tuple(value)
    elif method == "web":
        _require(isinstance(value, Mapping) and set(value) <= set(WEB_KEYS), f"{where}: web takes {', '.join(WEB_KEYS)}")
        hosts = value.get("hosts")
        _require(isinstance(hosts, list) and bool(hosts) and all(isinstance(h, str) and HOST_RE.fullmatch(h) for h in hosts),
                 f"{where}: web needs the site's host names")
        url = value.get("url")
        _require(isinstance(url, str) and is_allowed(url, hosts), f"{where}: web url must be https on one of its hosts")
        _require(isinstance(value.get("block_ads", False), bool), f"{where}: block_ads must be true or false")
        _require(value.get("open", "window") in WEB_OPEN, f"{where}: open must be {' or '.join(WEB_OPEN)}")
        _require(value.get("open", "window") == "window" or not value.get("block_ads"),
                 f"{where}: only a window of our own can block ads")
        targets = (url,)
    else:
        _require(value is True, f"{where}: preinstalled must be true")
        targets = ()
    detect = raw.get("detect")
    if detect is not None:
        _require(isinstance(detect, Mapping) and bool(detect) and set(detect) <= set(DETECT_KEYS)
                 and not ({"zalo_flavour", "appimage", "flatpak"} & set(detect) and len(detect) > 1),
                 f"{where}: detect needs {', '.join(DETECT_KEYS)} (zalo_flavour, appimage and flatpak alone)")
        _require("flatpak" not in detect or (isinstance(detect["flatpak"], str)
                                             and bool(FLATPAK_RE.fullmatch(detect["flatpak"]))),
                 f"{where}: detect flatpak must be a Flatpak app id")
        _require("flatpak" not in detect or method == "recipe", f"{where}: detect flatpak is for a recipe")
        _require("appimage" not in detect or (isinstance(detect["appimage"], str)
                                              and detect["appimage"].startswith("/opt/")
                                              and os.path.normpath(detect["appimage"]) == detect["appimage"]
                                              and detect["appimage"].endswith(".AppImage")),
                 f"{where}: detect appimage must be a plain path under /opt that ends in .AppImage")
        for key in ("file", "not_file"):
            # /etc for a setting a recipe writes, /opt for an app a recipe unpacks there (Ventoy), /usr/share/fonts for fonts.
            _require(key not in detect or (isinstance(detect[key], str)
                                           and detect[key].startswith(("/etc/", "/opt/", "/usr/share/fonts/"))
                                           and os.path.normpath(detect[key]) == detect[key]),
                     f"{where}: detect {key} must be a plain path under /etc, /opt or /usr/share/fonts")
    _require(method in ("flatpak", "apt", "web") or detect is not None, f"{where}: needs detect to know when it is installed")
    _require(method != "web" or detect is None, f"{where}: a website is installed when its launcher is there")
    badge = str(raw.get("badge") or "")
    _require(badge in ("", *BADGES), f"{where}: unknown badge {badge}")
    _require(bool(raw.get("icon") or raw.get("icon_name")), f"{where}: needs icon or icon_name")
    size = raw.get("size_mb")
    _require(isinstance(size, int) and size > 0, f"{where}: size_mb must be a positive integer")
    community = raw.get("community", False)
    _require(isinstance(community, bool), f"{where}: community must be true or false")
    _require(not community or method == "recipe", f"{where}: community only applies to a recipe")
    caramos = raw.get("caramos", False)
    _require(isinstance(caramos, bool), f"{where}: caramos must be true or false")
    _require(not caramos or method == "apt", f"{where}: caramos only applies to an apt package")
    recommends = raw.get("recommends", True)
    _require(isinstance(recommends, bool), f"{where}: recommends must be true or false")
    _require(recommends or method == "apt", f"{where}: recommends only applies to an apt package")
    web = value if method == "web" else {}
    alias = raw.get("flathub", "")
    _require(isinstance(alias, str) and (not alias or bool(FLATPAK_RE.fullmatch(alias))), f"{where}: invalid flathub id")
    _require(not alias or method != "flatpak", f"{where}: a Flathub app is found by its own id")
    warning = _parse_warning(raw["warning"], where) if "warning" in raw else None
    if warning is not None:
        warning = InstallWarning(heading=warning.heading, body=_sized(warning.body, size),
                                 points=_sized(warning.points, size), learn_more=warning.learn_more)
    remove_note = _bilingual(raw, "remove_note", where) if "remove_note" in raw else None
    recipe_source = str(raw.get("source", ""))
    _require(recipe_source in ("", *RECIPE_SOURCES), f"{where}: source is one of {', '.join(RECIPE_SOURCES)}")
    _require(not recipe_source or method == "recipe", f"{where}: source only applies to a recipe")
    # Every recipe says what it installs (owner, 2026-12-11: the "Nguồn cài" label), and a community build is not the
    # developer's, so it has no developer source and asks first: who packages it, and that the developer does not
    # support it.
    _require(method != "recipe" or bool(recipe_source) != community,
             f"{where}: a recipe has a source, or is a community build without one")
    _require(not community or warning is not None,
             f"{where}: a community build needs a warning: who packages it, and that the developer does not support it")
    _require(warning is None or method != "preinstalled", f"{where}: an app CaramOS comes with is never installed")
    keywords = _bilingual(raw, "keywords", where, is_list=True) if "keywords" in raw else None
    archive_packages = raw.get("archive_packages", [])
    _require(isinstance(archive_packages, list) and all(isinstance(p, str) and DEB_RE.fullmatch(p) for p in archive_packages),
             f"{where}: archive_packages needs package names")
    ubuntu = raw.get("ubuntu", [])
    _require(isinstance(ubuntu, list) and all(isinstance(p, str) and DEB_RE.fullmatch(p) for p in ubuntu),
             f"{where}: ubuntu needs package names")
    _require(not ubuntu or method in ("flatpak", "recipe"),
             f"{where}: ubuntu is for an app installed from Flathub or by a recipe")
    _require(not set(ubuntu) & set(archive_packages), f"{where}: a package is in ubuntu and archive_packages")
    needs_apt = raw.get("needs_apt", [])
    _require(isinstance(needs_apt, list) and all(isinstance(n, str) and NEED_RE.fullmatch(n) for n in needs_apt),
             f"{where}: needs_apt needs package names, or name>=version")
    _require(not needs_apt or method == "recipe", f"{where}: needs_apt is for a recipe")
    keep_source = _bilingual(raw, "keep_source", where) if "keep_source" in raw else None
    _require(keep_source is None or bool(alias or ubuntu),
             f"{where}: keep_source is for an app with another source (flathub or ubuntu)")
    return App(
        id=app_id,
        # "name_en": the name in English sessions, for the few apps whose name is Vietnamese (CaramOS Doanh nghiệp).
        name=str((raw.get("name_en") if raw.get("name_en") and not prefers_vietnamese() else raw.get("name")) or app_id),
        category=str(raw.get("category") or ""),
        method=method,
        targets=targets,
        summary=_bilingual(raw, "summary", where),
        pros=_sized(_bilingual(raw, "pros", where, is_list=True), size),
        cons=_sized(_bilingual(raw, "cons", where, is_list=True), size),
        size_mb=size,
        website=str(raw.get("website") or ""),
        icon=str(raw.get("icon") or ""),
        icon_name=str(raw.get("icon_name") or ""),
        badge=badge,
        detect=dict(detect) if detect else None,
        community=community,
        caramos=caramos,
        recommends=recommends,
        web_hosts=tuple(web.get("hosts") or ()),
        block_ads=bool(web.get("block_ads", False)),
        web_window=web.get("open", "window") == "window",
        flathub_alias=alias,
        warning=warning,
        remove_note=remove_note,
        recipe_source=recipe_source,
        keywords={language: tuple(words) for language, words in keywords.items()} if keywords else None,
        archive_packages=tuple(archive_packages),
        ubuntu_packages=tuple(ubuntu),
        keep_source=keep_source,
        needs_apt=tuple(needs_apt),
    )


def parse_catalog(data: Mapping[str, object], recipe_dir: Path | None = None) -> Catalog:
    _require(data.get("schema") == 1, "catalog schema must be 1")
    apps: dict[str, App] = {}
    for raw in data.get("apps") or []:
        _require(isinstance(raw, Mapping), "apps must be objects")
        app = _parse_app(raw, recipe_dir)
        _require(app.id not in apps, f"duplicate app id {app.id}")
        apps[app.id] = app

    categories = []
    for raw in data.get("categories") or []:
        category_id = str(raw.get("id", ""))
        _require(bool(ID_RE.fullmatch(category_id)), f"invalid category id {category_id!r}")
        categories.append(Category(category_id, _bilingual(raw, "title", f"category {category_id}"), str(raw.get("icon") or "")))
    known = {category.id for category in categories}
    for app in apps.values():
        _require(app.category in known, f"app {app.id}: unknown category {app.category}")
    flathub_ids = [app.flatpak_id or app.flathub_alias for app in apps.values() if app.flatpak_id or app.flathub_alias]
    _require(len(flathub_ids) == len(set(flathub_ids)), "two apps for the same Flathub id")
    ubuntu_ids = [package for app in apps.values() for package in app.ubuntu_packages[:1]]
    _require(len(ubuntu_ids) == len(set(ubuntu_ids)), "two apps for the same Ubuntu package")

    steps = []
    for raw in data.get("steps") or []:
        step_id = str(raw.get("id", ""))
        where = f"step {step_id}"
        _require(bool(ID_RE.fullmatch(step_id)), f"{where}: invalid id")
        choice = raw.get("choice")
        _require(choice in CHOICES, f"{where}: choice must be single or multi")
        step_apps = tuple(raw.get("apps") or ())
        default = tuple(raw.get("default") or ())
        _require(bool(step_apps), f"{where}: needs apps")
        for app_id in step_apps:
            _require(app_id in apps, f"{where}: unknown app {app_id}")
        _require(set(default) <= set(step_apps), f"{where}: default must be among its apps")
        _require(choice == "multi" or len(default) <= 1, f"{where}: single choice allows one default")
        # The picker asks about an app with a warning when it is ticked: never ticked for the user, and a check box
        # (a radio button cannot go back to unticked when the user says no).
        for app_id in step_apps:
            if apps[app_id].warning is not None:
                _require(app_id not in default, f"{where}: {app_id} has a warning, so it is never ticked by default")
                _require(choice == "multi", f"{where}: {app_id} has a warning, so its step must take any number")
        web_category = str(raw.get("web_category") or "")
        _require(not web_category or bool(ID_RE.fullmatch(web_category)), f"{where}: invalid web_category")
        link = _parse_step_link(raw["link"], where) if "link" in raw else None
        steps.append(Step(step_id, _bilingual(raw, "title", where), choice,
                          bool(raw.get("allow_none")), step_apps, default, web_category, link))
    return Catalog(apps=apps, steps=tuple(steps), categories=tuple(categories))


def _offered_on(data: Mapping[str, object], codename: str) -> Mapping[str, object]:
    """The catalog without the apps that "only_ubuntu" keeps for another Ubuntu release."""

    gone = {raw.get("id") for raw in data.get("apps") or []
            if codename and isinstance(raw, Mapping) and raw.get("only_ubuntu", codename) != codename}
    if not gone:
        return data
    return {**data, "apps": [raw for raw in data["apps"] if raw.get("id") not in gone],
            "steps": [{**raw, "apps": [app_id for app_id in raw.get("apps") or [] if app_id not in gone]}
                      for raw in data.get("steps") or []]}


def load_catalog(path: Path = CATALOG_FILE, recipe_dir: Path | None = RECIPE_DIR, *,
                 codename: str | None = None) -> Catalog:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise CatalogError(f"cannot read {path}: {exc}") from exc
    _require(isinstance(data, Mapping), f"{path}: not a JSON object")
    return parse_catalog(_offered_on(data, ubuntu.codename() if codename is None else codename), recipe_dir)


def more_apps_url(query: str = "", category: str = "") -> str:
    """The VNLF app site, searching for query and/or showing one of its categories when given."""

    params = {key: value for key, value in (("q", query.strip()), ("category", category)) if value}
    params["from"] = MORE_APPS_FROM
    return f"{MORE_APPS_URL}?{urllib.parse.urlencode(params)}"


def flathub_app(app_id: str, *, name: str, summary: str, size_mb: int, website: str = "", icon: str = "") -> App:
    """An app from Flathub that the catalog does not have, opened from an install link: installed and removed with the
    helper's flathub-install and flathub-remove (helper.py). icon: an absolute path to its icon, or empty."""

    return App(id=app_id, name=name or app_id, category="", method="flatpak", targets=(app_id,),
               summary={"vi": summary, "en": summary}, pros={"vi": [], "en": []}, cons={"vi": [], "en": []},
               size_mb=max(1, size_mb), website=website, icon=icon, icon_name="" if icon else "application-x-executable")


def apt_app(package: str, *, name: str, summary: str, website: str = "") -> App:
    """An app of the Ubuntu archive that the catalog does not have (Find apps, apt_apps.py): installed and removed with
    the helper's pkg-install and pkg-remove, its id the package name."""

    return App(id=package, name=name or package, category="", method="apt", targets=(package,),
               summary={"vi": summary, "en": summary}, pros={"vi": [], "en": []}, cons={"vi": [], "en": []},
               size_mb=1, website=website, icon="", icon_name="application-x-executable")


def data_dir() -> Path:
    """Where the UI reads catalog, icons and style; overridable for development only."""

    override = os.environ.get("CARAMOS_APP_CENTER_DATA")
    return Path(override) if override else DATA_DIR
