"""A recipe spec: one JSON file per app in usr/share/caramos-app-center/recipes/specs, named after the recipe (the
catalog's "install": {"recipe": "<name>"}). It is part of the root-owned package, like the catalog, so nothing a user
can edit decides what runs as root. load() checks it whole and refuses anything it does not know; docs/recipes.md
describes every field.

The kinds, and the "source" (Nguồn cài label) their catalog entry has:

    vendor-apt      the developer's apt repository: its key, checked against pinned fingerprints, and its source line
    vendor-deb      the developer's .deb, downloaded from the developer's own address
    appimage        the developer's AppImage, in /opt/caramos-apps/<recipe>
    archive         the developer's .tar.gz/.tar.xz/.zip, unpacked to /opt/caramos-apps/<recipe>
    cli             a command-line tool: an archive as above or an npm package, opened in a terminal window
    vendor-flatpak  the developer's own Flatpak repository (not Flathub), its key checked against pinned fingerprints
"""

from __future__ import annotations

import json
import os
import re
import urllib.parse
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path

from .. import ubuntu

SPEC_DIR = Path("/usr/share/caramos-app-center/recipes/specs")
APPS_DIR = Path("/opt/caramos-apps")
STATE_DIR = Path("/var/lib/caramos-app-center/recipes")
LAUNCHER_DIR = Path("/usr/share/applications")
COMMAND_DIR = Path("/usr/local/bin")
ICON_DIR = Path("/usr/share/caramos-app-center/icons")
APPARMOR_DIR = Path("/etc/apparmor.d")

KINDS = ("vendor-apt", "vendor-deb", "appimage", "archive", "cli", "vendor-flatpak")
# The catalog's "source" of an app of each kind (catalog.RECIPE_SOURCES, the "Nguồn cài" label).
SOURCE_OF_KIND = {"vendor-apt": "vendor-apt", "vendor-deb": "vendor-deb", "appimage": "vendor-appimage",
                  "archive": "vendor-archive", "cli": "cli", "vendor-flatpak": "vendor-flatpak"}
# The keys each kind takes, besides kind, name and the common ones.
COMMON_KEYS = {"kind", "name", "launcher", "purge", "files", "needs"}
KIND_KEYS = {
    "vendor-apt": {"key", "source", "packages", "debconf", "vendor_files", "purge_needs", "menu_entry"},
    "vendor-deb": {"download", "package", "debconf", "vendor_files"},
    "appimage": {"download", "file", "apparmor", "env"},
    "archive": {"download", "check", "commands", "env", "apparmor", "service", "executable"},
    "cli": {"download", "npm", "check", "commands", "env", "service"},
    "vendor-flatpak": {"flatpakref", "hosts", "fingerprints", "app", "branch", "remote"},
}
REQUIRED_KEYS = {
    "vendor-apt": {"key", "source", "packages"},
    "vendor-deb": {"download", "package"},
    "appimage": {"download", "file", "launcher"},
    "archive": {"download", "check", "launcher"},
    "cli": {"check", "commands", "launcher"},
    "vendor-flatpak": {"flatpakref", "hosts", "fingerprints", "app", "remote"},
}

NAME_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,40}$")
DEB_RE = re.compile(r"^[a-z0-9][a-z0-9+.-]+$")
HOST_RE = re.compile(r"^(?=.{1,253}$)([a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,63}$")
FINGERPRINT_RE = re.compile(r"^[0-9A-F]{40}$")
COMMAND_RE = re.compile(r"^[a-z0-9][a-z0-9._-]{0,40}$")
ENV_NAME_RE = re.compile(r"^[A-Z][A-Z0-9_]{0,63}$")
# A value the desktop entry and a shell script can both carry without quoting surprises.
ENV_VALUE_RE = re.compile(r"^[A-Za-z0-9 .,:!?()/_+=@%-]{0,200}$")
# Variables that change how every program runs, not one app's own setting.
ENV_DENIED = re.compile(r"^(PATH|HOME|SHELL|IFS|ENV|BASH_ENV|LD_.*|PYTHON.*|PERL.*|NODE_OPTIONS|GTK_MODULES|XDG_.*)$")
FLATPAK_ID_RE = re.compile(r"^[A-Za-z][A-Za-z0-9_-]*(\.[A-Za-z0-9_-]+){2,}$")
BRANCH_RE = re.compile(r"^[A-Za-z0-9._-]{1,40}$")
GITHUB_REPO_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,38}/[A-Za-z0-9_.-]{1,100}$")
ASSET_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.+{}-]{0,150}$")
NPM_RE = re.compile(r"^(@[a-z0-9][a-z0-9._-]*/)?[a-z0-9][a-z0-9._-]*$")
DEBCONF_RE = re.compile(r"^[a-z0-9][a-z0-9+.-]+ [a-z0-9][a-z0-9+./_-]+ (boolean|string|select) [A-Za-z0-9 ._/-]{0,100}$")
DESKTOP_TEXT_RE = re.compile(r"^[^\x00-\x1f;\\]{1,120}$")
CATEGORY_RE = re.compile(r"^[A-Za-z][A-Za-z0-9-]{0,40}$")
WM_CLASS_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,80}$")
MIME_RE = re.compile(r"^[a-z0-9-]+/[A-Za-z0-9.+_-]+$")
ICON_FILE_RE = re.compile(r"^[a-z0-9][a-z0-9.-]{0,60}\.(png|svg)$")
VERSION_FROM = ("url", "text")
# A GitHub release asset is on github.com and redirects to GitHub's file servers.
GITHUB_HOSTS = ("github.com", "release-assets.githubusercontent.com", "objects.githubusercontent.com")
ARCHIVE_SUFFIXES = (".tar.gz", ".tgz", ".tar.xz", ".tar.zst", ".zip")
# Where a spec may write or delete. Every path is absolute and plain (no "..", no "//").
APT_SOURCE_DIR = "/etc/apt/sources.list.d/"
APT_KEY_DIRS = ("/etc/apt/keyrings/",)
VENDOR_FILE_DIRS = ("/etc/apt/sources.list.d/", "/etc/apt/keyrings/", "/usr/share/keyrings/", "/etc/apt/trusted.gpg.d/",
                    "/etc/cron.daily/", "/etc/default/")
PURGE_DIRS = ("/etc/", "/opt/", "/var/lib/", "/usr/share/applications/")
FILE_DIRS = ("/etc/", "/usr/local/share/applications/")
SERVICE_DIR = Path("/etc/systemd/system")
# Where a service's system user may have its home (its data: Ollama's models). It is deleted with the user.
SERVICE_HOME_DIRS = ("/usr/share/", "/var/lib/")
SERVICE_ARGS_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._=:-]{0,40}( [A-Za-z0-9][A-Za-z0-9._=:-]{0,40}){0,5}$")


class SpecError(ValueError):
    """A spec that is not exactly what docs/recipes.md allows."""


class UnknownReleaseError(SpecError):
    """The spec's addresses name the Ubuntu release, and the App Center does not know this computer's."""


def _need(condition: object, message: str) -> None:
    if not condition:
        raise SpecError(message)


@dataclass(frozen=True)
class Version:
    """Where the version of the current download is read: from the address the download URL leads to ("url"), or
    from a text file ("text") at url. pattern: a regular expression with one group, the version."""

    source: str
    pattern: str
    url: str = ""


@dataclass(frozen=True)
class Page:
    """A page of the developer that names the newest download (Google's Android Studio page, the JSON manifest the
    Antigravity CLI installer reads): file, a regular expression whose group is the file's https address; version, one
    whose group is the version in that address; sha256 or sha512, one whose group is the file's checksum on the page
    ({file} in it stands for the file's name, so the sum is the one next to that file)."""

    url: str
    file: str
    version: str
    sha256: str = ""
    sha512: str = ""


@dataclass(frozen=True)
class Feed:
    """electron-builder's update feed (latest-linux.yml), the file the app's own updater reads (Chatbox, ClickUp, Msty
    Studio): its "version", and per file an address relative to the feed and a base64 sha512. file: a regular
    expression the whole name of the one file to download matches (ClickUp's names hold a build number)."""

    url: str
    file: str


@dataclass(frozen=True)
class Download:
    """What a vendor-deb, appimage, archive or cli recipe downloads: a fixed URL of the developer (hosts: every host
    it may end up on, after redirects), or the newest release of a GitHub repository (repo, an asset name that may
    hold {version}, tag: a regular expression with one group, the version). sha256_url: a file with the download's
    sha256 (GitHub releases have one for every asset). url and sha256_url may hold {version} when a text file gives
    the version. version: None when the recipe never offers an update itself (the package adds the developer's
    repository, which then updates it). page: a page that names the file, its version and its checksum (Page).
    feed: electron-builder's update feed, which gives all three (Feed)."""

    url: str = ""
    hosts: tuple[str, ...] = ()
    sha256_url: str = ""
    version: Version | None = None
    github_repo: str = ""
    github_asset: str = ""
    github_tag: str = ""
    page: Page | None = None
    feed: Feed | None = None

    @property
    def github(self) -> bool:
        return bool(self.github_repo)

    @property
    def checks_updates(self) -> bool:
        return self.github or self.page is not None or self.feed is not None or self.version is not None


@dataclass(frozen=True)
class Npm:
    """An npm package installed into /opt/caramos-apps/<recipe> with the system's Node.js (node: the lowest major
    version it runs on; Ubuntu 24.04 has 18). scripts: whether its install scripts may run (as root)."""

    package: str
    node: int = 18
    scripts: bool = False


@dataclass(frozen=True)
class Launcher:
    """The menu entry a recipe writes, /usr/share/applications/caramos-<recipe>.desktop. exec: a path inside the app's
    folder, or an absolute path (an apt package's program). terminal: the entry opens a terminal window running it."""

    name: str
    icon: str
    exec: str
    args: str = ""
    terminal: bool = False
    comment: Mapping[str, str] = field(default_factory=dict)
    categories: tuple[str, ...] = ()
    mime: tuple[str, ...] = ()
    wm_class: str = ""


@dataclass(frozen=True)
class AptKey:
    url: str
    fingerprints: tuple[str, ...]
    path: str


@dataclass(frozen=True)
class AptSource:
    """components is empty for a flat repository (DBeaver's, Sublime HQ's): its suite is a path that ends in "/",
    and apt reads its lists straight from <uris>/<suite>. Two recipes may name the same file (Sublime Text and
    Sublime Merge, one repository): it stays while either is installed."""

    path: str
    uris: str
    suites: str
    components: str
    architectures: str = "amd64"

    @property
    def deb822(self) -> bool:
        return self.path.endswith(".sources")

    @property
    def flat(self) -> bool:
        return self.suites.endswith("/")


@dataclass(frozen=True)
class Service:
    """A system service the app runs (Ollama's server), as its developer's manual install sets it up: a systemd unit
    /etc/systemd/system/<name>.service that runs exec (a program in the app's folder) with args, as a system user of
    its own whose home is its data. The unit, the user and the home go with the app; a user that was there before
    stays."""

    name: str
    description: str
    exec: str
    args: str
    user: str
    home: str

    @property
    def unit(self) -> Path:
        return SERVICE_DIR / f"{self.name}.service"


@dataclass(frozen=True)
class ConfigFile:
    """A setting the app reads from /etc (Codex: no update check of its own), or a menu entry that wins over the package's
    own one of the same name (Dropbox). Written only when there is no such file; removed with the app only when nobody
    changed it."""

    path: str
    content: str


@dataclass(frozen=True)
class Spec:
    recipe: str
    kind: str
    name: str
    launcher: Launcher | None = None
    purge: tuple[str, ...] = ()
    files: tuple[ConfigFile, ...] = ()
    needs: tuple[str, ...] = ()
    # vendor-apt
    key: AptKey | None = None
    source: AptSource | None = None
    packages: tuple[str, ...] = ()
    debconf: tuple[str, ...] = ()
    # Package -> the program its removal script cannot do without (Dropbox: apt-key, which Ubuntu 26.04 no longer has).
    # Where the program is missing, the package is cleared without that script (install._purge_packages).
    purge_needs: Mapping[str, str] = field(default_factory=dict)
    # The menu entry of packages that have none (Tailscale), in a small package of its own that needs them
    # (menu_package.py): "Uninstall" in the Start menu then removes the app, not only its icon.
    menu_entry: str = ""
    vendor_files: tuple[str, ...] = ()
    # vendor-deb, appimage, archive, cli
    download: Download | None = None
    package: str = ""
    file: str = ""
    apparmor: bool = False
    check: str = ""
    commands: Mapping[str, str] = field(default_factory=dict)
    env: Mapping[str, str] = field(default_factory=dict)
    executable: tuple[str, ...] = ()   # archive: files to make executable (Stability Matrix's zip loses the bit)
    npm: Npm | None = None
    service: Service | None = None
    # vendor-flatpak
    flatpakref: str = ""
    hosts: tuple[str, ...] = ()
    fingerprints: tuple[str, ...] = ()
    app: str = ""
    branch: str = "stable"
    remote: str = ""

    @property
    def source_label(self) -> str:
        return SOURCE_OF_KIND[self.kind]

    @property
    def app_dir(self) -> Path:
        """Where an appimage, archive or cli recipe puts the app."""

        return APPS_DIR / self.recipe

    @property
    def launcher_path(self) -> Path:
        return LAUNCHER_DIR / f"caramos-{self.recipe}.desktop"

    @property
    def appimage_path(self) -> Path:
        return self.app_dir / self.file

    @property
    def apparmor_path(self) -> Path:
        return APPARMOR_DIR / f"caramos-{self.recipe}"

    @property
    def apparmor_target(self) -> str:
        """The programs the AppArmor profile is for: the AppImage, or every program in an archive's folder (an Electron
        app's launcher starts its real binary, and that one makes the sandbox)."""

        return str(self.appimage_path) if self.kind == "appimage" else f"{self.app_dir}/**"

    @property
    def checks_updates(self) -> bool:
        """Whether the App Center itself finds a newer version (updates.recipe_updates): a download with a version, or
        an npm package. apt and Flatpak find theirs."""

        return self.npm is not None or (self.download is not None and self.download.checks_updates)


# --- checks of single values

def _text(value: object, where: str, pattern: re.Pattern[str] | None = None) -> str:
    _need(isinstance(value, str) and value.strip() == value and value, f"{where} must be a non-empty text")
    assert isinstance(value, str)
    _need(pattern is None or pattern.fullmatch(value), f"{where} is not allowed: {value!r}")
    return value


def _list(value: object, where: str, pattern: re.Pattern[str] | None = None, *, empty: bool = False) -> tuple[str, ...]:
    _need(isinstance(value, list) and (empty or value), f"{where} must be a list" + ("" if empty else " with items"))
    assert isinstance(value, list)
    items = tuple(_text(item, f"{where} item", pattern) for item in value)
    _need(len(set(items)) == len(items), f"{where} has an item twice")
    return items


def https_url(value: object, where: str) -> str:
    text = _text(value, where)
    parts = urllib.parse.urlsplit(text)
    _need(parts.scheme == "https" and parts.hostname and HOST_RE.fullmatch(parts.hostname) and not parts.username
          and not parts.password and parts.port is None and not any(c.isspace() for c in text),
          f"{where} must be a plain https address: {text!r}")
    return text


def url_host(url: str) -> str:
    return (urllib.parse.urlsplit(url).hostname or "").lower()


def _abs_path(value: object, where: str, dirs: tuple[str, ...]) -> str:
    text = _text(value, where)
    _need(text.startswith("/") and os.path.normpath(text) == text and any(text.startswith(d) for d in dirs)
          and len(text) > max(len(d) for d in dirs if text.startswith(d)),
          f"{where} must be a plain path under {', '.join(dirs)}: {text!r}")
    return text


def _rel_path(value: object, where: str) -> str:
    text = _text(value, where)
    _need(not text.startswith("/") and os.path.normpath(text) == text and not text.startswith("..")
          and "/../" not in text and text != ".", f"{where} must be a plain path inside the app's folder: {text!r}")
    return text


def _pattern(value: object, where: str) -> str:
    text = _text(value, where)
    try:
        compiled = re.compile(text)
    except re.error as exc:
        raise SpecError(f"{where} is not a regular expression: {exc}") from exc
    _need(compiled.groups == 1, f"{where} needs exactly one group, the version")
    return text


def _group(value: object, where: str, what: str) -> str:
    """A regular expression with one group, what it finds (a page's file address or checksum)."""

    text = _text(value, where)
    try:
        compiled = re.compile(text.replace("{file}", "x"))
    except re.error as exc:
        raise SpecError(f"{where} is not a regular expression: {exc}") from exc
    _need(compiled.groups == 1, f"{where} needs exactly one group, {what}")
    return text


def _keys(raw: Mapping[str, object], allowed: set[str], required: set[str], where: str) -> None:
    unknown = set(raw) - allowed
    _need(not unknown, f"{where}: unknown {', '.join(sorted(unknown))}")
    missing = required - set(raw)
    _need(not missing, f"{where}: needs {', '.join(sorted(missing))}")


def _bool(value: object, where: str) -> bool:
    _need(isinstance(value, bool), f"{where} must be true or false")
    return bool(value)


# --- the blocks

def _download(raw: object, where: str) -> Download:
    _need(isinstance(raw, Mapping), f"{where} must be an object")
    assert isinstance(raw, Mapping)
    if "github" in raw:
        _keys(raw, {"github"}, {"github"}, where)
        github = raw["github"]
        _need(isinstance(github, Mapping), f"{where}.github must be an object")
        assert isinstance(github, Mapping)
        _keys(github, {"repo", "asset", "tag"}, {"repo", "asset", "tag"}, f"{where}.github")
        repo = _text(github["repo"], f"{where}.github.repo", GITHUB_REPO_RE)
        asset = _text(github["asset"], f"{where}.github.asset", ASSET_RE)
        _need(asset.replace("{version}", "").count("{") == 0 and asset.count("}") == asset.count("{version}"),
              f"{where}.github.asset may only hold {{version}}")
        return Download(github_repo=repo, github_asset=asset, github_tag=_pattern(github["tag"], f"{where}.github.tag"),
                        hosts=GITHUB_HOSTS)
    if "page" in raw:
        _keys(raw, {"page", "hosts"}, {"page", "hosts"}, where)
        page = raw["page"]
        _need(isinstance(page, Mapping), f"{where}.page must be an object")
        assert isinstance(page, Mapping)
        _keys(page, {"url", "file", "version", "sha256", "sha512"}, {"url", "file", "version"}, f"{where}.page")
        _need(("sha256" in page) != ("sha512" in page), f"{where}.page needs sha256 or sha512, the file's checksum")
        hosts = _list(raw["hosts"], f"{where}.hosts", HOST_RE)
        page_url = https_url(page["url"], f"{where}.page.url")
        _need(url_host(page_url) in hosts, f"{where}.page.url must be on one of its hosts")
        sums = {name: _group(page[name], f"{where}.page.{name}", "the checksum") for name in ("sha256", "sha512")
                if name in page}
        return Download(hosts=hosts, page=Page(page_url, _group(page["file"], f"{where}.page.file", "the address"),
                                               _pattern(page["version"], f"{where}.page.version"), **sums))
    if "feed" in raw:
        _keys(raw, {"feed", "hosts"}, {"feed", "hosts"}, where)
        feed = raw["feed"]
        _need(isinstance(feed, Mapping), f"{where}.feed must be an object")
        assert isinstance(feed, Mapping)
        _keys(feed, {"url", "file"}, {"url", "file"}, f"{where}.feed")
        hosts = _list(raw["hosts"], f"{where}.hosts", HOST_RE)
        feed_url = https_url(feed["url"], f"{where}.feed.url")
        _need(url_host(feed_url) in hosts, f"{where}.feed.url must be on one of its hosts")
        file = _text(feed["file"], f"{where}.feed.file")
        try:
            re.compile(file)
        except re.error as exc:
            raise SpecError(f"{where}.feed.file is not a regular expression: {exc}") from exc
        return Download(hosts=hosts, feed=Feed(feed_url, file))
    _keys(raw, {"url", "hosts", "sha256", "version"}, {"url", "hosts"}, where)
    url = https_url(raw["url"], f"{where}.url")
    hosts = _list(raw["hosts"], f"{where}.hosts", HOST_RE)
    _need(url_host(url) in hosts, f"{where}.url must be on one of its hosts")
    sha256_url = ""
    if "sha256" in raw:
        sha = raw["sha256"]
        _need(isinstance(sha, Mapping) and set(sha) == {"url"}, f"{where}.sha256 needs exactly url")
        assert isinstance(sha, Mapping)
        sha256_url = https_url(sha["url"], f"{where}.sha256.url")
        _need(url_host(sha256_url) in hosts, f"{where}.sha256.url must be on one of its hosts")
    version = None
    if "version" in raw:
        ver = raw["version"]
        _need(isinstance(ver, Mapping), f"{where}.version must be an object")
        assert isinstance(ver, Mapping)
        source = ver.get("from")
        _need(source in VERSION_FROM, f"{where}.version.from is one of {', '.join(VERSION_FROM)}")
        if source == "url":
            _keys(ver, {"from", "pattern"}, {"from", "pattern"}, f"{where}.version")
            version = Version("url", _pattern(ver["pattern"], f"{where}.version.pattern"))
        else:
            _keys(ver, {"from", "pattern", "url"}, {"from", "pattern", "url"}, f"{where}.version")
            text_url = https_url(ver["url"], f"{where}.version.url")
            _need(url_host(text_url) in hosts, f"{where}.version.url must be on one of its hosts")
            version = Version("text", _pattern(ver["pattern"], f"{where}.version.pattern"), text_url)
    # The address of a version a text file names (Kiro's .../signed/{version}/deb/kiro-ide-{version}-...deb).
    for name, address in (("url", url), ("sha256.url", sha256_url)):
        _need("{" not in address.replace("{version}", "") and "}" not in address.replace("{version}", ""),
              f"{where}.{name} may only hold {{version}}")
        _need("{version}" not in address or (version is not None and version.source == "text"),
              f"{where}.{name} holds {{version}} only when a text file gives the version")
    return Download(url=url, hosts=hosts, sha256_url=sha256_url, version=version)


def _launcher(raw: object, where: str, kind: str) -> Launcher:
    _need(isinstance(raw, Mapping), f"{where} must be an object")
    assert isinstance(raw, Mapping)
    _keys(raw, {"name", "icon", "exec", "args", "terminal", "comment", "categories", "mime", "wm_class"},
          {"name", "icon", "exec"}, where)
    exec_ = _text(raw["exec"], f"{where}.exec")
    if exec_.startswith("/"):
        _need(os.path.normpath(exec_) == exec_ and exec_.startswith(("/usr/bin/", "/usr/games/", "/opt/")),
              f"{where}.exec must be a plain path under /usr/bin or /opt")
    else:
        _need(kind in ("appimage", "archive", "cli"), f"{where}.exec must be an absolute path for a {kind} recipe")
        _rel_path(exec_, f"{where}.exec")
    args = raw.get("args", "")
    _need(args in ("", "%U", "%u", "%F", "%f"), f"{where}.args is one of %U %u %F %f")
    comment = raw.get("comment", {})
    _need(isinstance(comment, Mapping) and set(comment) <= {"vi", "en"}, f"{where}.comment takes vi and en")
    for language, text in comment.items():
        _text(text, f"{where}.comment.{language}", DESKTOP_TEXT_RE)
    return Launcher(name=_text(raw["name"], f"{where}.name", DESKTOP_TEXT_RE),
                    icon=_text(raw["icon"], f"{where}.icon", ICON_FILE_RE), exec=exec_, args=str(args),
                    terminal=_bool(raw.get("terminal", False), f"{where}.terminal"), comment=dict(comment),
                    categories=_list(raw.get("categories", ["Utility"]), f"{where}.categories", CATEGORY_RE),
                    mime=_list(raw.get("mime", []), f"{where}.mime", MIME_RE, empty=True),
                    wm_class=_text(raw["wm_class"], f"{where}.wm_class", WM_CLASS_RE) if "wm_class" in raw else "")


def _env(raw: object, where: str) -> dict[str, str]:
    _need(isinstance(raw, Mapping) and raw, f"{where} must be an object with variables")
    assert isinstance(raw, Mapping)
    for name, value in raw.items():
        _need(isinstance(name, str) and ENV_NAME_RE.fullmatch(name) and not ENV_DENIED.fullmatch(name),
              f"{where}: variable {name!r} is not allowed")
        _need(isinstance(value, str) and ENV_VALUE_RE.fullmatch(value), f"{where}.{name}: value not allowed")
    return dict(raw)


def parse(recipe: str, raw: object) -> Spec:
    """The spec of `recipe` from its JSON object, or a SpecError that says what is wrong."""

    _need(NAME_RE.fullmatch(recipe), f"bad recipe name {recipe!r}")
    where = f"spec {recipe}"
    _need(isinstance(raw, Mapping), f"{where} must be a JSON object")
    assert isinstance(raw, Mapping)
    kind = raw.get("kind")
    _need(kind in KINDS, f"{where}: kind is one of {', '.join(KINDS)}")
    assert isinstance(kind, str)
    _keys(raw, COMMON_KEYS | KIND_KEYS[kind], {"kind", "name"} | REQUIRED_KEYS[kind], where)
    values: dict[str, object] = {"recipe": recipe, "kind": kind, "name": _text(raw["name"], f"{where}.name",
                                                                                  DESKTOP_TEXT_RE)}
    if "launcher" in raw:
        values["launcher"] = _launcher(raw["launcher"], f"{where}.launcher", kind)
    if "purge" in raw:
        values["purge"] = tuple(_abs_path(p, f"{where}.purge", PURGE_DIRS) for p in _list(raw["purge"], f"{where}.purge"))
    if "files" in raw:
        files = raw["files"]
        _need(isinstance(files, list) and files, f"{where}.files must be a list with items")
        assert isinstance(files, list)
        found = []
        for item in files:
            _need(isinstance(item, Mapping) and set(item) == {"path", "content"}, f"{where}.files: path and content")
            content = item["content"]
            _need(isinstance(content, str) and 0 < len(content) <= 4096 and content.endswith("\n"),
                  f"{where}.files content must be text that ends in a newline")
            found.append(ConfigFile(_abs_path(item["path"], f"{where}.files.path", FILE_DIRS), content))
        values["files"] = tuple(found)
    if "needs" in raw:
        values["needs"] = _list(raw["needs"], f"{where}.needs", DEB_RE)

    if kind == "vendor-apt":
        key = raw["key"]
        _need(isinstance(key, Mapping), f"{where}.key must be an object")
        assert isinstance(key, Mapping)
        _keys(key, {"url", "fingerprints", "path"}, {"url", "fingerprints", "path"}, f"{where}.key")
        key_path = _abs_path(key["path"], f"{where}.key.path", APT_KEY_DIRS)
        _need(key_path.endswith((".asc", ".gpg")), f"{where}.key.path ends in .asc or .gpg")
        values["key"] = AptKey(https_url(key["url"], f"{where}.key.url"),
                               _list(key["fingerprints"], f"{where}.key.fingerprints", FINGERPRINT_RE), key_path)
        source = raw["source"]
        _need(isinstance(source, Mapping), f"{where}.source must be an object")
        assert isinstance(source, Mapping)
        _keys(source, {"path", "uris", "suites", "components", "architectures"},
              {"path", "uris", "suites"}, f"{where}.source")
        path = _abs_path(source["path"], f"{where}.source.path", (APT_SOURCE_DIR,))
        _need(path.endswith((".list", ".sources")) and "/" not in path[len(APT_SOURCE_DIR):],
              f"{where}.source.path is a .list or .sources file of {APT_SOURCE_DIR}")
        # "*" is a suite and a component of its own name on some servers (Charm's repo.charm.sh/apt/ * *).
        word = re.compile(r"^([A-Za-z0-9._/-]{1,60}|\*)$")
        suites = _text(source["suites"], f"{where}.source.suites", word)
        # A flat repository (suites "/" or a path that ends in "/") has no components; any other has them.
        _need(("components" in source) != suites.endswith("/"),
              f"{where}.source: components, unless suites ends in / (a flat repository, which has none)")
        values["source"] = AptSource(path, https_url(source["uris"], f"{where}.source.uris"), suites,
                                     _text(source["components"], f"{where}.source.components",
                                           re.compile(r"^([A-Za-z0-9._-]+( [A-Za-z0-9._-]+)*|\*)$"))
                                     if "components" in source else "",
                                     _text(source.get("architectures", "amd64"), f"{where}.source.architectures",
                                           re.compile(r"^(amd64|all)$")))
        values["packages"] = _list(raw["packages"], f"{where}.packages", DEB_RE)
        _need(key_path != path, f"{where}: the key and the source are two files")
        if "menu_entry" in raw:
            entry = raw["menu_entry"]
            _need(isinstance(entry, str) and len(entry) <= 4096 and entry.startswith("[Desktop Entry]\n") and entry.endswith("\n")
                  and "launcher" not in raw, f"{where}.menu_entry is the text of a .desktop file, instead of a launcher")
            values["menu_entry"] = entry
        if "purge_needs" in raw:
            needs = raw["purge_needs"]
            _need(isinstance(needs, Mapping) and needs and set(needs) <= set(values["packages"]),
                  f"{where}.purge_needs must be an object with some of its packages")
            assert isinstance(needs, Mapping)
            values["purge_needs"] = {package: _abs_path(program, f"{where}.purge_needs.{package}", ("/usr/bin/",))
                                     for package, program in needs.items()}
    if kind == "vendor-deb":
        values["package"] = _text(raw["package"], f"{where}.package", DEB_RE)
    if kind in ("vendor-apt", "vendor-deb"):
        if "debconf" in raw:
            values["debconf"] = _list(raw["debconf"], f"{where}.debconf", DEBCONF_RE)
        if "vendor_files" in raw:
            values["vendor_files"] = tuple(_abs_path(p, f"{where}.vendor_files", VENDOR_FILE_DIRS)
                                           for p in _list(raw["vendor_files"], f"{where}.vendor_files"))
    if "download" in raw:
        values["download"] = download = _download(raw["download"], f"{where}.download")
        if kind == "vendor-deb":
            _need(not download.github or download.github_asset.endswith(".deb"), f"{where}: a vendor-deb downloads a .deb")
        if kind in ("archive", "cli") and download.github:
            _need(download.github_asset.endswith(ARCHIVE_SUFFIXES),
                  f"{where}: an archive is one of {', '.join(ARCHIVE_SUFFIXES)}")
    if kind == "appimage":
        values["file"] = file = _text(raw["file"], f"{where}.file", re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,80}\.AppImage$"))
        assert file
    if kind in ("appimage", "archive"):
        values["apparmor"] = _bool(raw.get("apparmor", False), f"{where}.apparmor")
    if kind in ("archive", "cli"):
        values["check"] = _rel_path(raw["check"], f"{where}.check")
    if "executable" in raw:
        values["executable"] = tuple(_rel_path(path, f"{where}.executable")
                                     for path in _list(raw["executable"], f"{where}.executable"))
    if kind == "cli":
        _need(("download" in raw) != ("npm" in raw), f"{where}: a cli recipe has download or npm, not both")
        if "npm" in raw:
            npm = raw["npm"]
            _need(isinstance(npm, Mapping), f"{where}.npm must be an object")
            assert isinstance(npm, Mapping)
            _keys(npm, {"package", "node", "scripts"}, {"package"}, f"{where}.npm")
            node = npm.get("node", 18)
            _need(isinstance(node, int) and not isinstance(node, bool) and 12 <= node <= 40, f"{where}.npm.node")
            values["npm"] = Npm(_text(npm["package"], f"{where}.npm.package", NPM_RE), int(node),
                                _bool(npm.get("scripts", False), f"{where}.npm.scripts"))
        launcher = values["launcher"]
        assert isinstance(launcher, Launcher)
        _need(launcher.terminal, f"{where}: a cli recipe's launcher opens a terminal (terminal: true)")
    if "commands" in raw:
        commands = raw["commands"]
        _need(isinstance(commands, Mapping) and commands, f"{where}.commands must be an object with commands")
        assert isinstance(commands, Mapping)
        values["commands"] = {_text(name, f"{where}.commands name", COMMAND_RE): _rel_path(target, f"{where}.commands.{name}")
                              for name, target in commands.items()}
    if "env" in raw:
        values["env"] = _env(raw["env"], f"{where}.env")
    if "service" in raw:
        service = raw["service"]
        _need(isinstance(service, Mapping), f"{where}.service must be an object")
        assert isinstance(service, Mapping)
        _keys(service, {"name", "description", "exec", "args", "user", "home"},
              {"name", "description", "exec", "user", "home"}, f"{where}.service")
        home = _abs_path(service["home"], f"{where}.service.home", SERVICE_HOME_DIRS)
        _need(home.count("/") == 3 and not home.endswith("/"), f"{where}.service.home is a folder right in "
                                                                 f"{' or '.join(SERVICE_HOME_DIRS)}")
        values["service"] = Service(
            _text(service["name"], f"{where}.service.name", NAME_RE),
            _text(service["description"], f"{where}.service.description", DESKTOP_TEXT_RE),
            _text(_rel_path(service["exec"], f"{where}.service.exec"), f"{where}.service.exec",
                  re.compile(r"^[A-Za-z0-9._/-]{1,120}$")),
            _text(service["args"], f"{where}.service.args", SERVICE_ARGS_RE) if "args" in service else "",
            _text(service["user"], f"{where}.service.user", re.compile(r"^[a-z][a-z0-9-]{1,30}$")), home)
    if kind == "vendor-flatpak":
        values["flatpakref"] = https_url(raw["flatpakref"], f"{where}.flatpakref")
        values["hosts"] = hosts = _list(raw["hosts"], f"{where}.hosts", HOST_RE)
        _need(url_host(str(values["flatpakref"])) in hosts, f"{where}.flatpakref must be on one of its hosts")
        values["fingerprints"] = _list(raw["fingerprints"], f"{where}.fingerprints", FINGERPRINT_RE)
        values["app"] = _text(raw["app"], f"{where}.app", FLATPAK_ID_RE)
        values["branch"] = _text(raw.get("branch", "stable"), f"{where}.branch", BRANCH_RE)
        values["remote"] = _text(raw["remote"], f"{where}.remote", NAME_RE)
    spec = Spec(**values)  # type: ignore[arg-type]
    if spec.launcher is not None and not spec.launcher.exec.startswith("/"):
        _need(kind != "appimage" or spec.launcher.exec == spec.file, f"{where}: an AppImage's launcher runs its file")
    return spec


# The addresses that may name the Ubuntu release: {ubuntu} is its name (noble), {ubuntu_number} its number (24.04).
RELEASE_FIELDS = (("key", "url"), ("source", "uris"), ("source", "suites"), ("download", "url"))


def for_release(raw: object, codename: str) -> object:
    """The spec's JSON with the release filled into RELEASE_FIELDS; anywhere else parse() refuses the braces or keeps
    them as they are."""

    if not isinstance(raw, Mapping):
        return raw
    filled = dict(raw)
    for block, name in RELEASE_FIELDS:
        values = filled.get(block)
        if not isinstance(values, Mapping) or "{ubuntu" not in str(values.get(name)):
            continue
        try:
            number = ubuntu.number(codename)
        except ubuntu.UnknownRelease as error:
            raise UnknownReleaseError(str(error)) from error
        text = str(values[name]).replace("{ubuntu}", codename).replace("{ubuntu_number}", number)
        filled[block] = {**values, name: text}
    return filled


def load(path: Path, *, codename: str | None = None) -> Spec:
    """The spec in a file, for this computer's Ubuntu release; its name (without .json) is the recipe's."""

    _need(path.suffix == ".json", f"{path} is not a .json file")
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise SpecError(f"cannot read {path}: {exc}") from exc
    return parse(path.stem, for_release(raw, ubuntu.codename() if codename is None else codename))


def spec_file(recipe: str, spec_dir: Path = SPEC_DIR) -> Path:
    return spec_dir / f"{recipe}.json"


def load_recipe(recipe: str, spec_dir: Path = SPEC_DIR) -> Spec | None:
    """The spec of a recipe, or None when the recipe is a script (or the name is not a recipe name)."""

    if not NAME_RE.fullmatch(recipe):
        return None
    path = spec_file(recipe, spec_dir)
    return load(path) if path.is_file() else None
