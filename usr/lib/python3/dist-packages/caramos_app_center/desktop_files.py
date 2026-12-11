"""Launchers (.desktop files) and autostart entries, read without GTK.

The classifier groups installed software by its launchers, and the UI switches autostart per user through
`set_autostart`. `configparser` mangles localized keys (`Name[vi]`), so the files are read with a small line reader.

Launchers come from the user's and the system's application directories (user first: the same desktop id in a
higher directory hides the lower one, and a `Hidden=true` file deletes the launcher). `NoDisplay`, `Hidden`, `TryExec`,
`OnlyShowIn` and `NotShowIn` are respected for the running session (`XDG_CURRENT_DESKTOP`; in Cinnamon, the way Cinnamon
itself reads them: see `desktop_names` and `shown_in`).

Turning autostart off writes `<user_dir>/<same file name>` the way the desktop's own Startup Applications does, plus a
marker key so turning it on again knows whether the file is ours to delete or the user's own to keep:
`X-GNOME-Autostart-enabled=false` in Cinnamon (Linux Mint's switch), `Hidden=true` in Xfce (Session and Startup's
box; xfce4-session reads no other key). In Cinnamon `Hidden=true` is what Startup Applications' remove button writes
over a system entry: the entry leaves its list. App Center 1.0 to 1.3 wrote it there too, so `repair_overrides` turns
those files into Linux Mint's switch again.
"""

from __future__ import annotations

import functools
import gettext
import os
import shlex
import shutil
import tempfile
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path

OVERRIDE_KEY = "X-CaramOS-App-Center-Override"
_ENTRY_GROUP = "[Desktop Entry]"


@dataclass(frozen=True)
class Launcher:
    desktop_id: str
    path: str
    name: str
    generic_name: str
    comment: str
    icon: str
    categories: tuple[str, ...]
    exec: str
    visible: bool
    flatpak_id: str
    appimage: str


@dataclass(frozen=True)
class AutostartItem:
    file_name: str
    name: str
    comment: str
    icon: str
    exec: str
    enabled: bool
    system_path: str
    user_path: str
    ours: bool
    # NoDisplay=true: a part of the system (the input method, the network icon) or an app whose own setting decides
    # whether it starts (Warpinator, Notes). It still starts at login; Linux Mint's Startup Applications hides it.
    no_display: bool = False
    # AutostartCondition (or X-GNOME-Autostart-condition): "GSettings <schema> <key>", "if-exists <file>",
    # "unless-exists <file>"; the session starts the file only when it holds.
    condition: str = ""
    # Hidden=true: it never starts. Xfce's Session and Startup lists it, switched off; Linux Mint's Startup
    # Applications does not list it at all (its remove button writes it).
    hidden: bool = False
    # Files of the same name in later system folders, which system_path hides: CaramOS's copy in
    # /etc/xdg/xdg-cinnamon/autostart belongs to no package, the file under it does (the package says what it is).
    hidden_system_paths: tuple[str, ...] = ()


def parse_desktop(text: str) -> dict[str, str]:
    """The keys of the first [Desktop Entry] group; later groups (actions) are ignored."""

    fields: dict[str, str] = {}
    inside = False
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("["):
            if inside:
                break
            inside = line == _ENTRY_GROUP
            continue
        if inside and "=" in line:
            key, _, value = line.partition("=")
            fields.setdefault(key.strip(), value.strip())
    return fields


# Where Ubuntu keeps the translations a desktop file names with X-Ubuntu-Gettext-Domain (the language packs), then
# the packages' own; GLib looks in both. Tests point it at a folder of their own.
GETTEXT_DIRS = (Path("/usr/share/locale-langpack"), Path("/usr/share/locale"))


@functools.lru_cache(maxsize=64)
def _catalog(domain: str, lang: str) -> gettext.NullTranslations:
    languages = list(dict.fromkeys((lang, lang.split("_")[0])))
    for folder in GETTEXT_DIRS:
        found = gettext.translation(domain, str(folder), languages, fallback=True)
        if type(found) is not gettext.NullTranslations:   # a catalog was found
            return found
    return gettext.NullTranslations()


def localized_value(fields: dict[str, str], key: str, lang: str) -> str:
    """`key[vi_VN]`, then `key[vi]`, then `key` translated in the file's gettext domain (X-GNOME-Gettext-Domain,
    X-Ubuntu-Gettext-Domain: gnome-keyring's "SSH Key Agent" is "Đại diện khóa SSH" only there), then `key`."""

    lang = lang.split(".")[0].split("@")[0]
    for candidate in dict.fromkeys((lang, lang.split("_")[0])):
        if candidate and (value := fields.get(f"{key}[{candidate}]")):
            return value
    value = fields.get(key, "")
    domain = fields.get("X-GNOME-Gettext-Domain") or fields.get("X-Ubuntu-Gettext-Domain")
    if value and domain and lang and not lang.startswith("en"):
        return _catalog(domain, lang).gettext(value)
    return value


def desktop_names(environ: Mapping[str, str]) -> list[str]:
    """The session's desktop names. Cinnamon also takes what is made for GNOME: Mint's Cinnamon menu lists
    gnome-terminal, whose launcher says `OnlyShowIn=GNOME;Unity;`, so "GNOME" follows "X-Cinnamon"."""

    names = [part for part in environ.get("XDG_CURRENT_DESKTOP", "").split(":") if part]
    if "X-Cinnamon" in names and "GNOME" not in names:
        names.insert(names.index("X-Cinnamon") + 1, "GNOME")
    return names


def _list(value: str) -> set[str]:
    return {part.strip().lower() for part in value.split(";") if part.strip()}


def shown_in(fields: dict[str, str], names: list[str]) -> bool:
    current = {name.lower() for name in names}
    only = _list(fields.get("OnlyShowIn", ""))
    if only and not only & current:
        return False
    if "x-cinnamon" in current:
        # cinnamon-session and the Cinnamon menu take GNOME's OnlyShowIn but not its NotShowIn: nm-applet, whose
        # autostart file says NotShowIn=KDE;GNOME;, runs in Cinnamon.
        current.discard("gnome")
        # ...and they skip a file that says NotShowIn=Cinnamon (the print queue applet of system-config-printer).
        current.add("cinnamon")
    return not (_list(fields.get("NotShowIn", "")) & current)


def application_dirs(home: Path, environ: Mapping[str, str]) -> list[Path]:
    data = Path(environ.get("XDG_DATA_HOME") or home / ".local" / "share")
    return [
        data / "applications",
        data / "flatpak" / "exports" / "share" / "applications",
        Path("/var/lib/flatpak/exports/share/applications"),
        Path("/usr/local/share/applications"),
        Path("/usr/share/applications"),
    ]


def autostart_dirs(environ: Mapping[str, str]) -> list[Path]:
    """The system's autostart folders, the first one winning, as the session reads them: Cinnamon's session has
    XDG_CONFIG_DIRS=/etc/xdg/xdg-cinnamon:/etc/xdg, and CaramOS switches some entries off for Cinnamon only in
    /etc/xdg/xdg-cinnamon/autostart (the print queue icon)."""

    dirs: list[Path] = []
    for part in (environ.get("XDG_CONFIG_DIRS") or "/etc/xdg").split(":"):
        if part.startswith("/") and Path(part) / "autostart" not in dirs:
            dirs.append(Path(part) / "autostart")
    return dirs or [Path("/etc/xdg/autostart")]


def _system_dirs(system_dir: Path | Sequence[Path]) -> list[Path]:
    return [system_dir] if isinstance(system_dir, Path) else list(system_dir)


def _read(path: Path) -> dict[str, str] | None:
    try:
        return parse_desktop(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def _true(value: str) -> bool:
    return value.strip().lower() == "true"


def _tryexec_found(command: str) -> bool:
    if not command:
        return True
    if "/" in command:
        return os.access(command, os.X_OK)
    return shutil.which(command) is not None


def _appimage(command: str) -> str:
    try:
        words = shlex.split(command)
    except ValueError:
        return ""
    return next((word for word in words if word.lower().endswith(".appimage")), "")


def scan_launchers(dirs: list[Path], names: list[str], lang: str) -> list[Launcher]:
    """`dirs` is highest priority first. Unreadable or malformed files are skipped, never fatal."""

    seen: set[str] = set()
    found: list[Launcher] = []
    for base in dirs:
        try:
            files = sorted(base.rglob("*.desktop"))
        except OSError:
            continue
        for path in files:
            desktop_id = "-".join(path.relative_to(base).parts)
            if desktop_id in seen:
                continue
            fields = _read(path)
            if fields is None or fields.get("Type", "Application") != "Application":
                continue
            if _true(fields.get("Hidden", "")):
                seen.add(desktop_id)  # a bare "Hidden=true" file deletes the launcher below it
                continue
            if not fields.get("Name"):
                continue
            seen.add(desktop_id)
            command = fields.get("Exec", "")
            visible = (
                not _true(fields.get("NoDisplay", ""))
                and shown_in(fields, names)
                and _tryexec_found(fields.get("TryExec", ""))
            )
            found.append(
                Launcher(
                    desktop_id=desktop_id,
                    path=str(path),
                    name=localized_value(fields, "Name", lang),
                    generic_name=localized_value(fields, "GenericName", lang),
                    comment=localized_value(fields, "Comment", lang),
                    icon=fields.get("Icon", ""),
                    categories=tuple(part for part in fields.get("Categories", "").split(";") if part),
                    exec=command,
                    visible=visible,
                    flatpak_id=fields.get("X-Flatpak", ""),
                    appimage=_appimage(command),
                )
            )
    return found


def _autostart_fields(system_dirs: list[Path], user_dir: Path,
                      file_name: str) -> tuple[dict[str, str], list[Path], bool] | None:
    """The fields of an entry, the user's file over the system's, and the system files of that name, the one it
    comes from first: the first system folder that has it wins (/etc/xdg/xdg-cinnamon/autostart over
    /etc/xdg/autostart)."""

    system_paths = [d / file_name for d in system_dirs if (d / file_name).is_file()]
    system = _read(system_paths[0]) if system_paths else None
    user = _read(user_dir / file_name) if (user_dir / file_name).is_file() else None
    if system is None and user is None:
        return None
    return {**(system or {}), **(user or {})}, system_paths if system is not None else [], user is not None


def scan_autostart(system_dir: Path | Sequence[Path], user_dir: Path, names: list[str],
                   lang: str) -> list[AutostartItem]:
    """system_dir: the system's autostart folder, or its folders with the first one winning (autostart_dirs)."""

    system_dirs = _system_dirs(system_dir)
    file_names: set[str] = set()
    for base in (*system_dirs, user_dir):
        try:
            file_names.update(path.name for path in base.glob("*.desktop"))
        except OSError:
            pass
    items: list[AutostartItem] = []
    for file_name in sorted(file_names):
        loaded = _autostart_fields(system_dirs, user_dir, file_name)
        if loaded is None:
            continue
        fields, system_paths, in_user = loaded
        if fields.get("Type", "Application") != "Application" or not shown_in(fields, names):
            continue
        hidden = _true(fields.get("Hidden", ""))
        # xfce4-session starts a file that says X-GNOME-Autostart-enabled=false; cinnamon-session does not.
        enabled = not hidden and (is_xfce(names) or fields.get("X-GNOME-Autostart-enabled", "").lower() != "false")
        items.append(
            AutostartItem(
                file_name=file_name,
                name=localized_value(fields, "Name", lang) or Path(file_name).stem,
                comment=localized_value(fields, "Comment", lang),
                icon=fields.get("Icon", ""),
                exec=fields.get("Exec", ""),
                enabled=enabled,
                system_path=str(system_paths[0]) if system_paths else "",
                user_path=str(user_dir / file_name) if in_user else "",
                ours=in_user and _true(fields.get(OVERRIDE_KEY, "")),
                no_display=_true(fields.get("NoDisplay", "")),
                condition=(fields.get("AutostartCondition") or fields.get("X-GNOME-Autostart-condition") or "").strip(),
                hidden=hidden,
                hidden_system_paths=tuple(str(path) for path in system_paths[1:]),
            )
        )
    return items


def is_xfce(names: list[str]) -> bool:
    return "XFCE" in names


# Apps that start at login only when their own setting is on: the autostart file starts them with --autostart and
# they quit at once otherwise. File name -> the GSettings schema and key of that setting.
OWN_SETTING = {"sticky.desktop": ("org.x.sticky", "autostart"),
               "warpinator-autostart.desktop": ("org.x.warpinator.preferences", "autostart")}


def own_setting(item: AutostartItem) -> tuple[str, str, bool] | None:
    """The setting that decides whether the item starts: (schema, key, whether the App Center may switch it).
    A known app's own "start at login" setting may be switched; a GSettings condition (the screen reader's) is only
    shown, because switching it does more than autostart."""

    if item.file_name in OWN_SETTING:
        return (*OWN_SETTING[item.file_name], True)
    parts = item.condition.split()
    if len(parts) == 3 and parts[0].lower() == "gsettings":
        return parts[1], parts[2], False
    return None


def file_condition_holds(item: AutostartItem, config_home: Path) -> bool:
    """False when an if-exists / unless-exists condition stops the file (cinnamon-session and gnome-session look in
    the user's config folder); True for every other file."""

    parts = item.condition.split(None, 1)
    if len(parts) != 2 or parts[0].lower() not in ("if-exists", "unless-exists"):
        return True
    path = Path(parts[1]) if parts[1].startswith("/") else config_home / parts[1]
    return path.exists() == (parts[0].lower() == "if-exists")


@dataclass(frozen=True)
class StartupGroups:
    """What starts at login, in the three groups of the Startup apps page."""

    apps: list[AutostartItem]      # what Linux Mint's Startup Applications lists, on or off
    settings: list[AutostartItem]  # hidden apps that start when their own setting is on (Notes, Warpinator)
    system: list[AutostartItem]    # hidden parts of the system that start at every login (input method, network)


def startup_groups(items: list[AutostartItem], config_home: Path, *, mint: bool = True) -> StartupGroups:
    """mint: Linux Mint's Startup Applications is the list (Cinnamon), which leaves out what is Hidden; Xfce's Session
    and Startup lists it, switched off."""

    apps, settings, system = [], [], []
    for item in items:
        if not item.no_display:
            if not (mint and item.hidden):
                apps.append(item)
        elif not item.enabled or not file_condition_holds(item, config_home):
            continue   # does not start at all
        elif own_setting(item) is not None:
            settings.append(item)
        else:
            system.append(item)
    return StartupGroups(apps, settings, system)


def _write_atomic(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, staging = tempfile.mkstemp(prefix=f".{path.name}.", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(text)
        os.chmod(staging, 0o644)
        os.replace(staging, path)
    except BaseException:
        try:
            os.unlink(staging)
        except OSError:
            pass
        raise


def set_autostart(item: AutostartItem, enabled: bool, user_dir: Path, names: list[str]) -> None:
    """Switch an item as the session's own Startup Applications would (the module's docstring). names: the session's
    desktop names (desktop_names)."""

    target = user_dir / item.file_name
    if enabled and item.ours:
        try:
            target.unlink()
        except FileNotFoundError:
            pass
        return
    if enabled and item.enabled and not target.is_file():
        return  # nothing overrides the system entry, so there is nothing to undo
    # The file we copy from: the user's own when there is one, else the system's.
    fields: dict[str, str] = {}
    for source in (item.system_path, str(target) if target.is_file() else ""):
        if source:
            fields.update(_read(Path(source)) or {})
    for key in ("Hidden", "X-GNOME-Autostart-enabled", OVERRIDE_KEY):
        fields.pop(key, None)
    fields["Hidden"] = "true" if not enabled and is_xfce(names) else "false"
    fields["X-GNOME-Autostart-enabled"] = "true" if enabled else "false"
    if item.ours or not target.is_file():
        fields[OVERRIDE_KEY] = "true"  # a file we create (or already made) is ours to delete later
    fields.setdefault("Type", "Application")
    body = "".join(f"{key}={value}\n" for key, value in fields.items())
    _write_atomic(target, f"{_ENTRY_GROUP}\n{body}")


def repair_overrides(user_dir: Path, system_dir: Path | Sequence[Path], names: list[str]) -> list[str]:
    """In Cinnamon, what App Center 1.0 to 1.3 switched off with Hidden=true becomes Linux Mint's switched-off entry
    (X-GNOME-Autostart-enabled=false): Startup Applications lists it again, still off, and it still does not start.
    Those are the files with our marker, and the account's own files with no system file under them (Flameshot's,
    from /etc/skel): Mint's remove button deletes such a file instead of hiding it. A hidden file over a system entry
    without our marker is Mint's remove and stays. Returns the file names changed; nothing in Xfce, where
    Hidden=true is the switch."""

    if is_xfce(names):
        return []
    changed = []
    try:
        paths = sorted(user_dir.glob("*.desktop"))
    except OSError:
        return []
    for path in paths:
        fields = _read(path) if path.is_file() and not path.is_symlink() else None
        if not fields or not _true(fields.get("Hidden", "")):
            continue
        if not _true(fields.get(OVERRIDE_KEY, "")) and any((d / path.name).exists() for d in _system_dirs(system_dir)):
            continue
        fields["Hidden"] = "false"
        fields["X-GNOME-Autostart-enabled"] = "false"
        body = "".join(f"{key}={value}\n" for key, value in fields.items())
        try:
            _write_atomic(path, f"{_ENTRY_GROUP}\n{body}")
        except OSError:
            continue
        changed.append(path.name)
    return changed


def add_autostart(launcher: Launcher, user_dir: Path) -> str:
    """Start an app at login, as Linux Mint's Startup Applications adds one: a file of this account's own in
    `user_dir`, named after the launcher, that runs the launcher's command. Returns its file name; an app that
    already starts at login from a file of that name is switched on instead."""

    fields = _read(Path(launcher.path)) or {}
    keep = {key: value for key, value in fields.items()
            if key.split("[")[0] in ("Name", "Comment", "Icon", "Exec", "TryExec", "Path", "Terminal")}
    keep.update(Type="Application", Hidden="false")
    keep["X-GNOME-Autostart-enabled"] = "true"
    keep.pop(OVERRIDE_KEY, None)
    name = launcher.desktop_id
    body = "".join(f"{key}={value}\n" for key, value in keep.items())
    _write_atomic(user_dir / name, f"{_ENTRY_GROUP}\n{body}")
    return name


def removable(item: AutostartItem) -> bool:
    """A file of this account's own with no system file under it (one the person or an app added): taking it away
    stops the program for good. A system file can only be switched off."""

    return bool(item.user_path) and not item.system_path and not item.ours


def remove_autostart(item: AutostartItem, user_dir: Path) -> None:
    if not removable(item):
        raise ValueError(f"{item.file_name} is not this account's own")
    try:
        (user_dir / item.file_name).unlink()
    except FileNotFoundError:
        pass
