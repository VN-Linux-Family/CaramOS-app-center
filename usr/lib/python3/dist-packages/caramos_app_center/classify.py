"""Turn what is installed into entries a person understands (spec 7.4: "Gom gói thành mục", "Chia hai tab", "Câu giải
thích").

The scan child fills a `Sources` bundle from the machine (dpkg, apt history, launchers, autostart, systemd units,
Flatpak, the App Center's own records) and `build_entries` turns it into `model.Entry` objects. Pure Python without
GTK, so the same code runs in the child process and in CI. Three shipped files steer it: classify.json (names,
sections and lists that correct the general rules), explain.json (one plain sentence for common things) and
protected.json (locks).

Each step only takes what the steps before it left:
 1. the installed apps of the App Center catalog claim their packages, Flatpak, AppImage or website launcher, and a
    catalog app installed from another of its sources (its Flathub or Ubuntu twin, sources.py) claims that copy: one
    entry per app, whichever source it came from;
 2. other Flatpak apps, 3. Flatpak runtimes, 4. AppImages with a launcher no package owns;
 5. Linux kernels, one entry per version;
 6. the other deb packages, grouped by source package, then put in a tab and section;
 7. launchers, units and autostart items join the entry of the package that owns their file; an autostart item no
    package owns joins the entry that runs the same program, or becomes an entry of its own.
"""

from __future__ import annotations

import json
import os
import re
import shlex
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import datetime
from fnmatch import fnmatchcase
from pathlib import Path

from . import sources as srcs
from . import texts
from .aptview import AptView
from .catalog import FLATPAK_RE, App, Catalog
from .desktop_files import AutostartItem, Launcher
from .flatpak_info import FlatpakEvent, FlatpakRef
from .model import SECTIONS, Entry, Kind, Origin, Tab
from .pkgdb import AptEvent, Package
from .protected import LockContext, Protected, ProtectedError, kernel_version_of, load_protected
from .units import Unit

# An apt run of the CaramOS update service (tests/data/inventory/README.md): no Requested-By line, "install --yes" in
# its command line, and not a run of the App Center helper, whose command line sets APT::Status-Fd.
UPDATE_SIGNATURE = "install --yes"
HELPER_SIGNATURE = "APT::Status-Fd"
ZALO_APPIMAGE = "/usr/local/bin/Zalo.AppImage"  # where the zalo-full recipe puts it
# linux-image-6.14.0-37-generic, linux-modules(-extra)-…, linux-headers-…, and headers without a flavour
# (linux-headers-6.8.0-90, linux-hwe-6.14-headers-6.14.0-37). Group 1 is the version without the flavour.
KERNEL_RE = re.compile(r"^linux-(?:image|modules|modules-extra|headers|[a-z0-9.]+(?:-[a-z0-9.]+)*-headers)-"
                       r"(\d+\.\d+\.\d+-\d+)(?:-[a-z][a-z0-9-]*)?$")
KERNEL_NAME = {"vi": "Nhân Linux {}", "en": "Linux kernel {}"}
KERNEL_RUNNING = {"vi": "Máy đang dùng bản này.", "en": "This computer runs this version."}
KERNEL_NEWER = {"vi": "Bản mới, máy sẽ dùng sau khi khởi động lại.",
                "en": "A newer version this computer will use after a restart."}
KERNEL_OLD = {"vi": "Bản cũ, máy không dùng.", "en": "An older version this computer does not use."}
DRIVER_PATTERNS = ("nvidia-driver-*", "xserver-xorg-video-nvidia*", "linux-firmware")
SECTION_KINDS = {"windows": Kind.APP, "background": Kind.SERVICE, "commands": Kind.COMMAND, "web": Kind.WEB,
                 "caramos": Kind.COMPONENT, "session": Kind.SESSION, "services": Kind.SERVICE,
                 "settings": Kind.SETTINGS, "drivers": Kind.DRIVER, "libraries": Kind.LIBRARY}
SECTION_TABS = {section: tab for tab, sections in SECTIONS.items() for section in sections}
SECTION_ORDER = {section: i for i, section in enumerate(SECTION_TABS)}
# A program found by name lives in one of these, so /usr/bin/flameshot and flameshot are the same program.
PROGRAM_DIRS = frozenset({"/usr/local/sbin", "/usr/local/bin", "/usr/sbin", "/usr/bin", "/sbin", "/bin", "/usr/games"})
# Programs that run another program: matching an autostart line on them would join unrelated entries.
RUNNERS = frozenset({"sh", "bash", "dash", "zsh", "python3", "python", "perl"})
APPLICATIONS = "/usr/share/applications"
CLASSIFY_LISTS = ("everyday_apps", "desktop_environment_sources", "caramos_update_added")
TOOLS = ("update-center", "driver-check")


class RulesError(Exception):
    """classify.json, explain.json or protected.json is missing or malformed."""


@dataclass
class Sources:
    """Everything the scan read. A source that could not be read stays empty; baseline None means unknown (no
    readable /var/log/installer/initial-status.gz)."""

    # packages; dict keys are package names (another architecture's copy is `name:arch`, as in pkgdb)
    packages: dict[str, Package] = field(default_factory=dict)
    automatic: set[str] = field(default_factory=set)
    baseline: set[str] | None = None
    apt_events: list[AptEvent] = field(default_factory=list)
    owners: dict[str, str] = field(default_factory=dict)  # file path -> package; launchers, autostart and unit files
    program_files: dict[str, list[str]] = field(default_factory=dict)  # package -> its files in /usr/bin and the like
    # apt's cache has one view per name, so these two are keyed by Package.name, without the architecture
    apt_origins: dict[str, str] = field(default_factory=dict)  # "distro", "caramos-repo", "other:<label>" or "local"
    apt_summaries: dict[str, str] = field(default_factory=dict)  # package name -> translated short description
    apt_views: dict[str, AptView] = field(default_factory=dict)  # as read: installed and candidate versions
    # desktop
    launchers: list[Launcher] = field(default_factory=list)
    autostart: list[AutostartItem] = field(default_factory=list)
    # systemd
    units: list[Unit] = field(default_factory=list)
    # other installs
    flatpaks: list[FlatpakRef] = field(default_factory=list)
    flatpak_events: list[FlatpakEvent] = field(default_factory=list)
    catalog_installed: set[str] = field(default_factory=set)
    zalo_state: dict | None = None
    zalo_state_mtime: float | None = None
    web_launchers: dict[str, str] = field(default_factory=dict)  # catalog id of a website -> path of its launcher
    app_center_records: list[dict] = field(default_factory=list)  # history.jsonl
    file_sizes: dict[str, int] = field(default_factory=dict)  # AppImage path -> bytes
    file_mtimes: dict[str, float] = field(default_factory=dict)  # AppImage path -> modification time


@dataclass(frozen=True)
class Rules:
    classify: dict
    explain: dict
    protected: Protected
    lock_context: LockContext
    lang: str


def _read_json(path: Path) -> object:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as error:
        raise RulesError(f"cannot read {path}: {error}") from error


def _bilingual(value: object) -> bool:
    return isinstance(value, dict) and all(isinstance(value.get(k), str) and value[k].strip() for k in ("vi", "en"))


# A theme icon name for classify.json "icons": the icon of a part whose own launchers carry a wrong one.
ICON_NAME_RE = re.compile(r"^[a-z0-9][a-z0-9._-]{0,80}$")


def _check_classify(data: object) -> dict:
    if not isinstance(data, dict) or data.get("schema") != 1:
        raise RulesError("classify.json is not a schema 1 file")
    names, sections, tools = data.get("names"), data.get("sections"), data.get("tools")
    if not isinstance(names, dict) or not all(_bilingual(v) for v in names.values()):
        raise RulesError("classify.json: every name needs vi and en")
    if not isinstance(sections, dict) or not all(v in SECTION_TABS for v in sections.values()):
        raise RulesError("classify.json: sections must name known sections")
    if not isinstance(tools, dict) or not all(v in TOOLS for v in tools.values()):
        raise RulesError("classify.json: unknown tool")
    for key in CLASSIFY_LISTS:
        if not isinstance(data.get(key), list) or not all(isinstance(v, str) for v in data[key]):
            raise RulesError(f"classify.json: {key} must be a list of names")
    icons = data.setdefault("icons", {})
    if not isinstance(icons, dict) or not all(isinstance(v, str) and ICON_NAME_RE.fullmatch(v) for v in icons.values()):
        raise RulesError("classify.json: icons must map names to theme icon names")
    return data


def _check_explain(data: object) -> dict:
    if not isinstance(data, dict) or data.get("schema") != 1 or not isinstance(data.get("entries"), dict):
        raise RulesError("explain.json is not a schema 1 file")
    for key, value in data["entries"].items():
        if not _bilingual(value) or not all(isinstance(value.get(k, ""), str) for k in ("use_vi", "use_en")):
            raise RulesError(f"explain.json: {key} needs vi and en")
    return data


def load_rules(data_dir: Path, lock_context: LockContext, lang: str) -> Rules:
    try:
        protected = load_protected(data_dir / "protected.json")
    except ProtectedError as error:
        raise RulesError(str(error)) from error
    return Rules(_check_classify(_read_json(data_dir / "classify.json")),
                 _check_explain(_read_json(data_dir / "explain.json")), protected, lock_context, lang)


def is_update_run(event: AptEvent) -> bool:
    """An apt run of the CaramOS update service: nobody asked for it through sudo or pkexec, its command line has
    "install --yes", and it is not a run of the App Center helper."""

    return (not event.requested_by and UPDATE_SIGNATURE in event.commandline
            and HELPER_SIGNATURE not in event.commandline)


def program_key(command: str) -> str:
    """What an Exec line runs, comparable between spellings: `env A=1 /usr/bin/foo --x` and `foo` both give "foo";
    `flatpak run … org.foo.App` gives "flatpak:org.foo.App"; another path is kept whole. "" when nothing usable."""

    try:
        words = shlex.split(command)
    except ValueError:
        return ""
    if words and os.path.basename(words[0]) == "env":
        words = words[1:]
        while words and (words[0].startswith("-") or "=" in words[0]):
            words = words[1:]
    if not words:
        return ""
    program = os.path.normpath(words[0]) if "/" in words[0] else words[0]
    folder, base = os.path.split(program)
    if base == "flatpak" and "run" in words:
        app = next((w for w in words[words.index("run") + 1:] if FLATPAK_RE.fullmatch(w)), "")
        return f"flatpak:{app}" if app else ""
    if base in RUNNERS:
        return ""
    return base if folder in PROGRAM_DIRS or not folder else program


def _current_installs(events: list[AptEvent]) -> dict[str, AptEvent]:
    """The apt run that installed each package as it is now: the first install after its last removal."""

    found: dict[str, AptEvent] = {}
    for event in sorted(events, key=lambda e: e.start):
        for name in event.removed:
            found.pop(name, None)
        for name, _, _ in event.installed:
            found.setdefault(name, event)
    return found


def _flatpak_installs(events: list[FlatpakEvent]) -> dict[tuple[str, str, str], datetime]:
    """When each Flatpak (installation, id, branch) was installed as it is now. Flatpak names its changes in words
    ("deploy install", "pull", "deploy update", "uninstall"); an install is a change whose last word is install."""

    found: dict[tuple[str, str, str], datetime] = {}
    for event in sorted(events, key=lambda e: e.time):
        key = (event.installation, event.app_id, event.branch)
        last = event.change.split()[-1] if event.change.split() else ""
        if last == "uninstall":
            found.pop(key, None)
        elif last == "install":
            found.setdefault(key, event.time)
    return found


def _record_date(records: list[dict], app_id: str) -> str:
    """The date of the first successful App Center install of app_id in history.jsonl, or ""."""

    for record in records:
        if (isinstance(record, dict) and record.get("action") == "install" and record.get("ok") is True
                and isinstance(record.get("items"), list) and app_id in record["items"]):
            try:
                return datetime.fromisoformat(str(record.get("time"))).date().isoformat()
            except ValueError:
                continue
    return ""


@dataclass
class _Group:
    """An entry being built."""

    id: str
    type: str  # catalog, flatpak, runtime, appimage, kernel, deb or autostart
    source: str = ""
    packages: list[str] = field(default_factory=list)
    own: list[str] = field(default_factory=list)  # catalog: the app's own packages (apt targets or detect.deb)
    launchers: list[Launcher] = field(default_factory=list)
    units: list[Unit] = field(default_factory=list)
    autostart: list[AutostartItem] = field(default_factory=list)
    app: App | None = None
    flatpak: FlatpakRef | None = None
    appimage: str = ""
    kernel_base: str = ""
    own_installed: bool = True   # catalog: installed the catalog's own way (not only from a twin)
    catalog_sources: list[str] = field(default_factory=list)   # catalog: Entry.catalog_sources


class _Builder:
    def __init__(self, sources: Sources, catalog: Catalog, rules: Rules) -> None:
        self.s, self.catalog, self.rules = sources, catalog, rules
        self.lang = "vi" if rules.lang.lower().startswith("vi") else "en"
        self.names: dict = rules.classify["names"]
        self.icons: dict = rules.classify["icons"]
        self.explain: dict = rules.explain["entries"]
        self.update_added_names = set(rules.classify["caramos_update_added"])
        self.everyday = set(rules.classify["everyday_apps"])
        self.by_source: dict[str, list[str]] = defaultdict(list)
        for name in sorted(sources.packages):
            self.by_source[sources.packages[name].source].append(name)
        self.installs = _current_installs(sources.apt_events)
        self.flatpak_installs = _flatpak_installs(sources.flatpak_events)
        self.claimed: set[str] = set()
        self.claimed_launchers: set[str] = set()
        self.claimed_flatpaks: set[tuple[str, str, str]] = set()
        # The packages the App Center installed from a .deb file the person opened (history.jsonl deb-install).
        self.file_debs = {str(item) for record in sources.app_center_records
                          if record.get("action") == "deb-install" and record.get("ok") is True
                          for item in (record.get("items") if isinstance(record.get("items"), list) else ())}

    # Packages: ownership, origin (rules 8 and 9)

    def owner(self, path: str) -> str:
        """The package that owns path, also under its other merged-/usr spelling (dpkg knows /lib/x, systemd says
        /usr/lib/x)."""

        if not path:
            return ""
        found = self.s.owners.get(path)
        if found is None:
            alias = path[4:] if path.startswith("/usr/") else "/usr" + path if path.startswith(
                ("/lib/", "/lib64/", "/bin/", "/sbin/")) else ""
            found = self.s.owners.get(alias) if alias else None
        return found if found in self.s.packages else ""

    def launcher_owner(self, launcher: Launcher) -> str:
        # A launcher edited in the menu is a copy in ~/.local/share/applications; the original keeps its package.
        return self.owner(launcher.path) or self.owner(f"{APPLICATIONS}/{launcher.desktop_id}")

    def is_update_added(self, name: str) -> bool:
        event = self.installs.get(name)
        return self.s.packages[name].name in self.update_added_names or (event is not None and is_update_run(event))

    def by_person(self, name: str) -> bool:
        event = self.installs.get(name)
        return event is not None and bool(event.requested_by) and not is_update_run(event)

    def install_date(self, name: str) -> str:
        event = self.installs.get(name)
        return event.start.date().isoformat() if event else ""

    def pulled_in(self, names: list[str]) -> str:
        """The day a person's install brought every one of names, none of them in the baseline (when it is known);
        else "". It covers a service or an app a metapackage from another source pulled in: `apt install php-fpm`
        brings php8.3-fpm as automatic."""

        baseline = self.s.baseline or set()
        if not names or not all(n not in baseline and self.by_person(n) and not self.is_update_added(n) for n in names):
            return ""
        return min(self.installs[n].start for n in names).date().isoformat()

    def package_origin(self, names: list[str], runs: bool = False) -> tuple[bool | None, Origin, str, str]:
        """user_installed, origin, repo_label and installed_on of a group of packages. runs: the group has a service,
        a timer or a launcher in the menu, so packages a person's install pulled in count as theirs too."""

        baseline, automatic = self.s.baseline, self.s.automatic
        manual = [n for n in names if n not in automatic]
        if baseline is not None:
            mine = [n for n in manual if n not in baseline and not self.is_update_added(n)]
        else:
            mine = [n for n in manual if not self.is_update_added(n) and self.by_person(n)]
        added = any(self.is_update_added(n) for n in names)
        main = (mine or [n for n in manual if baseline is None or n not in baseline] or manual or names or [""])[0]
        when = self.install_date(main) if main else ""
        if mine:
            origin, label = self.apt_origin(main)
            return True, origin, label, when
        if runs and (day := self.pulled_in(names)):  # all automatic: a manual one pulled_in takes is in mine already
            origin, label = self.apt_origin(main)
            return True, origin, label, day
        if added:
            return False, Origin.UPDATE_ADDED, "", when
        if baseline is None:
            return None, Origin.UNKNOWN, "", when
        if all(n in baseline for n in names):
            return False, Origin.PREINSTALLED, "", when
        origin, label = self.apt_origin(main)
        return False, origin, label, when

    def apt_origin(self, name: str) -> tuple[Origin, str]:
        value = self.s.apt_origins.get(self.s.packages[name].name if name in self.s.packages else name, "")
        if value == "distro":
            return Origin.DISTRO, ""
        if value == "caramos-repo":
            return Origin.CARAMOS_REPO, ""
        if value.startswith("other:"):
            return Origin.OTHER_REPO, value[len("other:"):]
        if name in self.file_debs:
            return Origin.FILE, ""  # a .deb the person opened with the App Center (helper deb-install)
        return Origin.UNKNOWN, ""  # "local": installed from a file, from no software archive the computer knows

    def claim_sources(self, names: list[str]) -> list[str]:
        """names with every other package of their source packages, minus what is claimed already."""

        found = sorted({m for n in names for m in self.by_source[self.s.packages[n].source]} - self.claimed)
        self.claimed.update(found)
        return found

    # Rules 1 to 6: the groups

    def twins_installed(self, app: App) -> list[srcs.Source]:
        """The sources of app other than its own way whose copy is on the computer: its Flathub twin in the system
        installation, its Ubuntu twin with every package."""

        found = []
        for source in srcs.sources_of(app)[1:]:
            if source.key == srcs.FLATHUB_KEY:
                if self.twin_flatpak(source.app.flatpak_id) is not None:
                    found.append(source)
            elif all(package in self.s.packages for package in source.app.targets):
                found.append(source)
        return found

    def twin_flatpak(self, flatpak_id: str) -> FlatpakRef | None:
        return next((r for r in self.s.flatpaks if r.kind == "app" and r.app_id == flatpak_id
                     and r.installation == "system"
                     and (r.installation, r.app_id, r.branch) not in self.claimed_flatpaks), None)

    def catalog_groups(self) -> list[_Group]:
        groups = []
        twins = {app.id: found for app in self.catalog.apps.values() if (found := self.twins_installed(app))}
        for app_id in sorted(set(self.s.catalog_installed) | set(twins)):
            app = self.catalog.apps.get(app_id)
            if app is None:
                continue
            group = _Group(f"web:{app_id}" if app.method == "web" else f"catalog:{app_id}", "catalog", app=app)
            group.own_installed = app_id in self.s.catalog_installed
            detect = app.detect or {}
            # caramos-<recipe>: the package of a recipe's menu entry (recipe_kinds/menu_package.py).
            menu = f"caramos-{app.recipe}" if app.method == "recipe" else ""
            group.own = [n for n in dict.fromkeys((*app.apt_packages, detect.get("deb", ""), menu)) if n in self.s.packages]
            if not group.own_installed:
                group.own = []   # an apt app's packages are only its own when its detection says it is installed
            group.packages = self.claim_sources(group.own)
            # A recipe of the vendor-flatpak kind installs the developer's own Flatpak (detect flatpak): the system's.
            flatpak_id = app.flatpak_id or str(detect.get("flatpak") or "")
            if flatpak_id:
                refs = [r for r in self.s.flatpaks if r.kind == "app" and r.app_id == flatpak_id
                        and (r.installation, r.app_id, r.branch) not in self.claimed_flatpaks]
                group.flatpak = next((r for r in refs if app.flatpak_id or r.installation == "system"), None)
                if group.flatpak and not group.own_installed and app.flatpak_id:
                    group.flatpak = None   # a Flathub app the catalog does not see installed (a user installation)
                if group.flatpak:
                    self.claimed_flatpaks.add((group.flatpak.installation, flatpak_id, group.flatpak.branch))
            self.claim_twins(group, twins.get(app_id, []))
            if not group.own_installed and not group.catalog_sources:
                continue
            if "zalo_flavour" in detect:
                group.appimage = ZALO_APPIMAGE
            elif "appimage" in detect:
                group.appimage = detect["appimage"]
            if app.method == "recipe" and not group.launchers:
                # The menu entry a spec recipe writes (recipe_kinds.system.write_launcher), and Ventoy's.
                found = [l for l in self.s.launchers if l.desktop_id == f"caramos-{app.recipe}.desktop"]
                if found:
                    group.launchers = found
                    self.claimed_launchers.update(l.desktop_id for l in found)
            if app.method == "web" and (path := self.s.web_launchers.get(app_id, "")):
                found = [l for l in self.s.launchers if l.path == path]
                group.launchers = found
                self.claimed_launchers.update([l.desktop_id for l in found] or [Path(path).name])
            groups.append(group)
        return groups

    def claim_twins(self, group: _Group, twins: list[srcs.Source]) -> None:
        """The copies of the app from its other sources join its entry (owner 14/12: one row per app, its sources
        named). group.catalog_sources: its own way first when installed, then each twin found."""

        app = group.app
        assert app is not None
        if len(srcs.sources_of(app)) < 2:
            return
        names = [app.source] if group.own_installed else []
        for source in twins:
            if source.key == srcs.FLATHUB_KEY:
                ref = self.twin_flatpak(source.app.flatpak_id)
                if ref is None or group.flatpak is not None:
                    continue
                group.flatpak = ref
                self.claimed_flatpaks.add((ref.installation, ref.app_id, ref.branch))
            else:
                packages = [p for p in source.app.targets if p in self.s.packages]
                group.own = list(dict.fromkeys((*group.own, *packages)))
                group.packages = [*group.packages, *self.claim_sources(packages)]
            names.append(source.kind)
        group.catalog_sources = names

    def flatpak_groups(self) -> list[_Group]:
        groups, seen = [], set()
        for ref in self.s.flatpaks:
            if (ref.installation, ref.app_id, ref.branch) in self.claimed_flatpaks:
                continue
            app = ref.kind == "app"
            entry_id = f"flatpak:{ref.app_id}" if app else f"flatpak-runtime:{ref.app_id}/{ref.branch}"
            if entry_id in seen:  # the same one in the system and the user installation
                entry_id = f"{entry_id}@{ref.installation}"
            seen.add(entry_id)
            groups.append(_Group(entry_id, "flatpak" if app else "runtime", flatpak=ref))
        return groups

    def appimage_groups(self, taken: set[str]) -> list[_Group]:
        groups: dict[str, _Group] = {}
        for launcher in self.s.launchers:
            if (launcher.appimage and launcher.appimage not in taken and not launcher.flatpak_id
                    and launcher.desktop_id not in self.claimed_launchers and not self.launcher_owner(launcher)):
                groups.setdefault(launcher.appimage, _Group(f"appimage:{launcher.appimage}", "appimage",
                                                            appimage=launcher.appimage))
        return list(groups.values())

    def kernel_groups(self) -> list[_Group]:
        by_base: dict[str, list[str]] = defaultdict(list)
        for name in sorted(self.s.packages):
            if name not in self.claimed and (match := KERNEL_RE.match(name)):
                by_base[match.group(1)].append(name)
        groups = []
        for base, names in by_base.items():
            self.claimed.update(names)
            image = next((n for n in names if n.startswith("linux-image-")), names[0])
            groups.append(_Group(f"kernel:{kernel_version_of(image)}", "kernel", packages=names, kernel_base=base))
        return groups

    def deb_groups(self) -> list[_Group]:
        groups = []
        for source, names in self.by_source.items():
            left = [n for n in names if n not in self.claimed]
            if left:
                self.claimed.update(left)
                groups.append(_Group(f"deb:{source}", "deb", source=source, packages=left))
        return groups

    # Rule 7: what joins which group

    def attach(self, groups: list[_Group]) -> list[_Group]:
        """Joins launchers, units and autostart items to groups; returns the groups of autostart items left alone."""

        by_package = {name: g for g in groups for name in g.packages}
        by_flatpak = {}
        for g in groups:
            if g.flatpak and g.flatpak.kind == "app":
                by_flatpak.setdefault(g.flatpak.app_id, g)
        by_appimage = {g.appimage: g for g in groups if g.appimage}
        for launcher in self.s.launchers:
            if launcher.desktop_id in self.claimed_launchers:
                continue
            owner = self.launcher_owner(launcher)
            target = (by_package.get(owner) if owner else None) or by_flatpak.get(launcher.flatpak_id) or (
                by_appimage.get(launcher.appimage) if launcher.appimage else None)
            if target:
                target.launchers.append(launcher)
        for unit in self.s.units:
            target = by_package.get(self.owner(unit.fragment))
            if target:
                target.units.append(unit)
        alone: list[AutostartItem] = []
        for item in self.s.autostart:
            owner = next(filter(None, map(self.owner, (item.system_path, *item.hidden_system_paths))), "")
            target = by_package.get(owner)
            if target:
                target.autostart.append(item)
            else:
                alone.append(item)
        lone_groups = []
        programs = [(g, self.programs(g)) for g in groups] if alone else []
        for item in alone:
            key = program_key(item.exec)
            target = next((g for g, keys in programs if key and key in keys), None)
            if target:
                target.autostart.append(item)
            else:
                lone_groups.append(_Group(f"autostart:{item.file_name}", "autostart", autostart=[item]))
        return lone_groups

    def programs(self, group: _Group) -> set[str]:
        keys = {program_key(l.exec) for l in group.launchers}
        if group.appimage:
            keys.add(program_key(shlex.quote(group.appimage)))
        if group.flatpak:
            keys.add(f"flatpak:{group.flatpak.app_id}")
        keys.discard("")
        return keys

    # Texts (rules 10 and 11)

    def visible(self, group: _Group) -> list[Launcher]:
        return [l for l in group.launchers if l.visible]

    def display_package(self, group: _Group) -> str:
        """The package a group is best known by: the one named like its source, else the first one chosen by hand."""

        if group.source in group.packages:
            return group.source
        manual = [n for n in group.packages if n not in self.s.automatic]
        return (manual or group.packages or [""])[0]

    def named(self, keys: list[str]) -> str:
        return next((self.names[k][self.lang] for k in keys if k in self.names), "")

    def describe(self, group: _Group, keys: list[str], summary: str = "") -> tuple[str, str]:
        """The explanation and usage: the catalog's summary, explain.json by keys, the launcher's comment, the
        package's description."""

        found = [self.explain[k] for k in dict.fromkeys(keys) if k in self.explain]
        usage = next((e[f"use_{self.lang}"] for e in found if e.get(f"use_{self.lang}")), "")
        if summary:
            return summary, usage
        if found:
            return found[0][self.lang], usage
        launchers = self.visible(group) + [l for l in group.launchers if not l.visible]
        comment = next((l.comment for l in launchers if l.comment), "") or next(
            (l.generic_name for l in launchers if l.generic_name), "")
        if comment:
            return comment, usage
        main = self.display_package(group)
        if main:
            package = self.s.packages[main]
            text = (self.s.apt_summaries.get(package.name, "") if self.lang == "vi" else "") or package.summary
            if text:
                return text, usage
        return next((a.comment for a in group.autostart if a.comment), ""), usage

    def text_keys(self, group: _Group, *extra: str) -> list[str]:
        return [*sorted({u.name for u in group.units}), *group.packages, *([group.source] if group.source else []),
                *extra, *sorted(a.file_name for a in group.autostart)]

    # Rule 12 and the shared fields

    def lock(self, group: _Group, kind: Kind) -> str:
        protected, context = self.rules.protected, self.rules.lock_context
        for name in group.packages:
            if found := protected.package_lock(self.s.packages[name], context):
                return found.reason
        if kind == Kind.SESSION:
            for item in group.autostart:
                if found := protected.autostart_lock(item.file_name):
                    return found.reason
        # Ruling R64: a unit of the lock list locks its entry too, so the entry offers no Remove (spec 7.7). It is
        # matched on the unit's own name as the scan lists it; D-Bus aliases (dbus-org.bluez.service) are not.
        for name in sorted({unit.name for unit in group.units}):
            if found := protected.service_lock(name):
                return found.reason
        return ""

    def tool(self, group: _Group) -> str:
        names = [group.source, *group.packages]
        return next((tool for pattern, tool in self.rules.classify["tools"].items()
                     if any(fnmatchcase(n, pattern) for n in names if n)), "")

    def warning(self, group: _Group) -> str:
        return next((w for n in group.packages if (w := self.rules.protected.warning(self.s.packages[n].name))), "")

    def common(self, group: _Group, kind: Kind) -> dict:
        visible = self.visible(group)
        # classify.json icons first: cinnamon-settings-daemon's only launcher with an icon is its hidden automount
        # helper, whose icon is a folder.
        icon = next((self.icons[k] for k in [group.source, *group.packages] if k in self.icons), "") or next(
            (l.icon for l in visible + group.launchers if l.icon), "") or next(
            (a.icon for a in group.autostart if a.icon), "")
        launchers = [l.desktop_id for l in sorted(visible, key=lambda l: l.desktop_id)]
        launchers += sorted(l.desktop_id for l in group.launchers if not l.visible)
        return dict(icon=icon, categories=tuple(dict.fromkeys(c for l in visible for c in l.categories)),
                    packages=tuple(group.packages), launchers=tuple(dict.fromkeys(launchers)),
                    units=tuple(sorted({u.name for u in group.units})),
                    autostart=tuple(sorted({a.file_name for a in group.autostart})),
                    disk_bytes=sum(self.s.packages[n].installed_kib * 1024 for n in group.packages),
                    version=self.s.packages[main].version if (main := self.display_package(group)) else "",
                    lock=self.lock(group, kind), tool=self.tool(group), warning=self.warning(group))

    # One entry per group

    def deb_entry(self, group: _Group) -> Entry:
        visible = self.visible(group)
        user, origin, label, when = self.package_origin(group.packages, runs=bool(group.units or visible))
        kind, tab, section = self.place(group, user is True)
        source = group.source
        name = (self.named([source, *group.packages])
                or (visible[0].name if len(visible) == 1 else source[:1].upper() + source[1:] if visible else "")
                or next((a.name for a in group.autostart), "") or self.display_package(group))
        explanation, usage = self.describe(group, self.text_keys(group))
        return Entry(id=group.id, name=name, kind=kind, tab=tab, section=section, origin=origin, user_installed=user,
                     installed_on=when, repo_label=label, explanation=explanation, usage=usage,
                     **self.common(group, kind))

    def place(self, group: _Group, user: bool) -> tuple[Kind, Tab, str]:
        """Rule 6: the first that matches."""

        names = [group.source, *group.packages]
        section = next((s for pattern, s in self.rules.classify["sections"].items()
                        if any(fnmatchcase(n, pattern) for n in names)), "")
        if section:
            return SECTION_KINDS[section], SECTION_TABS[section], section
        if any(fnmatchcase(n, p) for n in names for p in DRIVER_PATTERNS):
            return Kind.DRIVER, Tab.SYSTEM, "drivers"
        visible = self.visible(group)
        if visible:
            desktop = any(fnmatchcase(group.source, p) for p in self.rules.classify["desktop_environment_sources"])
            if any("Settings" in l.categories for l in visible) or (desktop and group.source not in self.everyday):
                return Kind.SETTINGS, Tab.SYSTEM, "settings"
            return Kind.APP, Tab.YOURS, "windows"
        if group.units:
            return (Kind.SERVICE, Tab.YOURS, "background") if user else (Kind.SERVICE, Tab.SYSTEM, "services")
        if group.autostart:
            return Kind.SESSION, Tab.SYSTEM, "session"
        if user and any(self.s.program_files.get(n) for n in group.packages):
            return Kind.COMMAND, Tab.YOURS, "commands"
        return Kind.LIBRARY, Tab.SYSTEM, "libraries"

    def catalog_entry(self, group: _Group) -> Entry:
        app, ref, baseline = group.app, group.flatpak, self.s.baseline
        assert app is not None
        # Firefox is in the catalog as an app CaramOS comes with; an app that came with the system is not one the
        # App Center installed, and neither is an apt app whose packages were all there when the system was installed.
        came_with_system = bool(group.packages) and (
            app.preinstalled or (baseline is not None and bool(group.own) and all(n in baseline for n in group.own)))
        if not group.own_installed:
            # Only from another source: where that copy came from, as the entry of a plain Flatpak or package says
            # it, so the backup keeps the source (applist.py) and Remove takes that copy.
            if group.catalog_sources[0] == srcs.FLATHUB:
                user, origin, label, when = True, Origin.FLATHUB, "", ""
            else:
                user, origin, label, when = self.package_origin(group.packages)
        elif came_with_system:
            user, origin, label, when = self.package_origin(group.packages)
        else:
            user, origin, label = True, Origin.CATALOG, ""
            when = self.package_origin(group.packages)[3] if group.packages else ""
        if not when and ref:
            when = self.flatpak_date(ref)
        when = when or _record_date(self.s.app_center_records, app.id)
        # Zalo's version and time are in the zalo-full recipe's state file; another catalog AppImage (CHITUP Office)
        # has no version to show, and its file's time says when it came.
        zalo = "zalo_flavour" in (app.detect or {})
        if not when and group.appimage:
            moment = self.s.zalo_state_mtime if zalo else self.s.file_mtimes.get(group.appimage)
            if moment is not None:
                when = datetime.fromtimestamp(moment).date().isoformat()
        web = app.method == "web"
        kind = Kind.WEB if web else Kind.APP
        fields = self.common(group, kind)
        if ref:
            fields["disk_bytes"] += ref.size_bytes
            fields["version"] = ref.version
        if group.appimage:
            fields["disk_bytes"] += self.s.file_sizes.get(group.appimage, 0)
            if zalo:
                fields["version"] = str((self.s.zalo_state or {}).get("tag") or "").removeprefix("v")
        icon = str(app.icon_path()) if app.icon else app.icon_name
        fields["icon"] = icon or fields["icon"]
        summary = str(app.summary.get(self.lang) or app.summary.get("en") or "")
        explanation, usage = self.describe(group, self.text_keys(group), summary)
        return Entry(id=group.id, name=app.name, kind=kind, tab=Tab.YOURS, section="web" if web else "windows",
                     origin=origin, user_installed=user, installed_on=when, repo_label=label, explanation=explanation,
                     usage=usage, flatpak_id=ref.app_id if ref else "", flatpak_installation=ref.installation if ref else "",
                     appimage=group.appimage, catalog_id=app.id, catalog_sources=tuple(group.catalog_sources),
                     **fields)

    def flatpak_date(self, ref: FlatpakRef) -> str:
        moment = self.flatpak_installs.get((ref.installation, ref.app_id, ref.branch))
        return moment.date().isoformat() if moment else ""

    def flatpak_entry(self, group: _Group) -> Entry:
        ref = group.flatpak
        assert ref is not None
        app = group.type == "flatpak"
        kind = Kind.APP if app else Kind.LIBRARY
        fields = self.common(group, kind)
        launchers = self.visible(group) or group.launchers
        name = (self.named([ref.app_id]) or (launchers[0].name if len(launchers) == 1 else "") or ref.name
                or ref.app_id)
        explanation, usage = self.describe(group, [ref.app_id])
        flathub = ref.origin == "flathub"
        fields.update(disk_bytes=ref.size_bytes, version=ref.version, icon=fields["icon"] or (ref.app_id if app else ""))
        return Entry(id=group.id, name=name, kind=kind, tab=Tab.YOURS if app else Tab.SYSTEM,
                     section="windows" if app else "libraries", origin=Origin.FLATHUB if flathub else Origin.OTHER_REPO,
                     user_installed=app, installed_on=self.flatpak_date(ref), repo_label="" if flathub else ref.origin,
                     explanation=explanation, usage=usage, flatpak_id=ref.app_id, flatpak_installation=ref.installation,
                     **fields)

    def appimage_entry(self, group: _Group) -> Entry:
        fields = self.common(group, Kind.APP)
        fields["disk_bytes"] = self.s.file_sizes.get(group.appimage, 0)
        launchers = self.visible(group) or group.launchers
        explanation, usage = self.describe(group, [])
        return Entry(id=group.id, name=launchers[0].name if launchers else Path(group.appimage).stem,
                     kind=Kind.APP, tab=Tab.YOURS, section="windows", origin=Origin.APPIMAGE, user_installed=True,
                     explanation=explanation, usage=usage, appimage=group.appimage, **fields)

    def kernel_entry(self, group: _Group, shared: set[str]) -> Entry:
        user, origin, label, when = self.package_origin(group.packages)
        numbers = tuple(int(n) for n in re.findall(r"\d+", group.kernel_base))
        short = ".".join(map(str, numbers[:2]))
        running_match = KERNEL_RE.match(f"linux-image-{self.rules.lock_context.running_kernel}")
        running = tuple(int(n) for n in re.findall(r"\d+", running_match.group(1))) if running_match else ()
        if numbers == running:
            sentence = KERNEL_RUNNING
        elif running and numbers > running:
            sentence = KERNEL_NEWER
        else:
            sentence = KERNEL_OLD
        fields = self.common(group, Kind.KERNEL)
        fields["version"] = self.s.packages[next((n for n in group.packages if n.startswith("linux-image-")),
                                                 group.packages[0])].version
        return Entry(id=group.id, name=KERNEL_NAME[self.lang].format(group.kernel_base if short in shared else short),
                     kind=Kind.KERNEL, tab=Tab.SYSTEM, section="drivers", origin=origin, user_installed=user,
                     installed_on=when, repo_label=label, explanation=sentence[self.lang], **fields)

    def autostart_entry(self, group: _Group) -> Entry:
        item = group.autostart[0]
        explanation, usage = self.describe(group, [item.file_name])
        return Entry(id=group.id, name=self.named([item.file_name]) or item.name, kind=Kind.SESSION, tab=Tab.SYSTEM,
                     section="session", explanation=explanation, usage=usage, **self.common(group, Kind.SESSION))

    def build(self) -> list[Entry]:
        catalog = self.catalog_groups()
        flatpaks = self.flatpak_groups()
        appimages = self.appimage_groups({g.appimage for g in catalog if g.appimage})
        kernels = self.kernel_groups()
        debs = self.deb_groups()
        groups = catalog + flatpaks + appimages + kernels + debs
        lone = self.attach(groups)
        shorts = [".".join(re.findall(r"\d+", g.kernel_base)[:2]) for g in kernels]
        shared = {s for s in shorts if shorts.count(s) > 1}
        entries = [self.catalog_entry(g) for g in catalog]
        entries += [self.flatpak_entry(g) for g in flatpaks]
        entries += [self.appimage_entry(g) for g in appimages]
        entries += [self.kernel_entry(g, shared) for g in kernels]
        entries += [self.deb_entry(g) for g in debs]
        entries += [self.autostart_entry(g) for g in lone]
        return sorted(entries, key=lambda e: (SECTION_ORDER.get(e.section, 99), texts.fold(e.name), e.id))


def build_entries(sources: Sources, catalog: Catalog, rules: Rules) -> list[Entry]:
    """One entry per thing a person recognises, sorted by section and name."""

    return _Builder(sources, catalog, rules).build()
