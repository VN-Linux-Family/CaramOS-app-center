"""What the Installed page lists: one entry per thing a person recognises (an app, a service, a CaramOS part, a
library), with where it came from, what it is for, what belongs to it and whether it may be removed.

No GTK here: the scan child process builds entries (classify.py) and hands them to the window as JSON, through
`entry_to_dict` and `entry_from_dict`.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, fields
from enum import StrEnum


class Kind(StrEnum):
    APP = "app"
    SERVICE = "service"
    COMMAND = "command"
    WEB = "web"
    SESSION = "session"
    SETTINGS = "settings"
    KERNEL = "kernel"
    DRIVER = "driver"
    COMPONENT = "component"
    LIBRARY = "library"


class Tab(StrEnum):
    YOURS = "yours"
    SYSTEM = "system"


class Origin(StrEnum):
    CATALOG = "catalog"
    FLATHUB = "flathub"
    DISTRO = "distro"
    CARAMOS_REPO = "caramos-repo"
    OTHER_REPO = "other-repo"
    APPIMAGE = "appimage"
    FILE = "file"   # a .deb the person opened with the App Center (local_files.py), from no archive the computer knows
    WEBSITE = "website"
    PREINSTALLED = "preinstalled"
    UPDATE_ADDED = "update-added"
    UNKNOWN = "unknown"


# The groups of each tab, in the order the page shows them.
SECTIONS = {Tab.YOURS: ("windows", "background", "commands", "web"),
            Tab.SYSTEM: ("caramos", "session", "services", "settings", "drivers", "libraries")}


@dataclass(frozen=True)
class UpdateInfo:
    current: str
    new: str
    download_bytes: int
    source: str  # "apt", "flatpak", "zalo" or "recipe" (a spec recipe's own check, recipe_updates.py)
    # An apt row's packages that have a newer version and that the helper upgrades (not held, not a kernel or a graphics
    # driver, not a package of the Update Center): what its Update button sends (updates.upgrade_packages).
    packages: tuple[str, ...] = ()


def update_info_to_dict(info: UpdateInfo) -> dict:
    """Plain JSON types: the packages as a list."""

    return {**asdict(info), "packages": list(info.packages)}


def update_info_from_dict(data: dict) -> UpdateInfo:
    """An UpdateInfo from its JSON form: its packages as a tuple, none when an older App Center wrote it."""

    return UpdateInfo(**{**data, "packages": tuple(data.get("packages") or ())})


@dataclass(frozen=True, kw_only=True)
class Entry:
    # identity and display
    id: str
    name: str
    icon: str = ""
    kind: Kind
    tab: Tab
    section: str
    # where it came from; installed_on is an ISO date or ""
    origin: Origin = Origin.UNKNOWN
    user_installed: bool | None = None
    installed_on: str = ""
    repo_label: str = ""
    # texts
    explanation: str = ""
    usage: str = ""
    categories: tuple[str, ...] = ()
    # what belongs to it: package names, the Flatpak, the AppImage file, the catalog app, launcher desktop ids,
    # unit names and autostart file names
    packages: tuple[str, ...] = ()
    flatpak_id: str = ""
    flatpak_installation: str = ""
    appimage: str = ""
    catalog_id: str = ""
    launchers: tuple[str, ...] = ()
    # A catalog app with more than one source (sources.py): where the copies on this computer come from, the one the
    # entry's buttons act on first, each as catalog.App.source says it ("ubuntu", "flathub", "vendor-deb"...). One
    # entry for the app, whichever source it was installed from (owner 14/12); () for every other entry.
    catalog_sources: tuple[str, ...] = ()
    units: tuple[str, ...] = ()
    autostart: tuple[str, ...] = ()
    # numbers and state
    disk_bytes: int = 0
    ram_bytes: int | None = None
    version: str = ""
    update: UpdateInfo | None = None
    # safety and tools: lock is a protected.Lock reason or ""; tool is "", "update-center" or "driver-check";
    # warning is "" or one of protected.WARNINGS: "firewall", "veyon", "printing", "bluetooth", "modem", "discovery"
    lock: str = ""
    tool: str = ""
    warning: str = ""


_ENUMS = {"kind": Kind, "tab": Tab, "origin": Origin}
_TUPLES = frozenset({"categories", "packages", "launchers", "units", "autostart", "catalog_sources"})


def entry_to_dict(entry: Entry) -> dict:
    """Plain JSON types: enums as their values, tuples as lists, `update` as a dict or None."""

    data: dict = {}
    for field in fields(Entry):
        value = getattr(entry, field.name)
        if isinstance(value, StrEnum):
            value = value.value
        elif isinstance(value, tuple):
            value = list(value)
        elif isinstance(value, UpdateInfo):
            value = update_info_to_dict(value)
        data[field.name] = value
    return data


def entry_from_dict(data: dict) -> Entry:
    values: dict = {}
    for field in fields(Entry):
        if field.name not in data:
            continue  # a field the sender did not know keeps its default
        value = data[field.name]
        if field.name in _ENUMS:
            value = _ENUMS[field.name](value)
        elif field.name in _TUPLES:
            value = tuple(value)
        elif field.name == "update" and value is not None:
            value = update_info_from_dict(value)
        values[field.name] = value
    return Entry(**values)
