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
from fnmatch import fnmatchcase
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
    # The system's own file starts it, whatever this account's file says: False where the system ships it switched
    # off (CaramOS Xfce's colour profiles, in /etc/xdg/caramos-xfce/autostart) or has no file of that name.
    system_enabled: bool = True
    # An app whose own window switches it at login with a file under the home folder (OWN_FLAG): whether only that
    # file stops it (its autostart file starts it). enabled is False when either stops it.
    flagged: bool = False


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
    gnome-terminal, whose launcher says `OnlyShowIn=GNOME;Unity;`, so "GNOME" follows "X-Cinnamon". (velocitty, the
    terminal of Mint 27, names no desktop.)"""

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
                      file_name: str) -> tuple[dict[str, str], dict[str, str] | None, list[Path], bool] | None:
    """The fields of an entry, the user's file over the system's; the system's own fields; and the system files of
    that name, the one it comes from first: the first system folder that has it wins (/etc/xdg/xdg-cinnamon/autostart
    over /etc/xdg/autostart)."""

    system_paths = [d / file_name for d in system_dirs if (d / file_name).is_file()]
    system = _read(system_paths[0]) if system_paths else None
    user = _read(user_dir / file_name) if (user_dir / file_name).is_file() else None
    if system is None and user is None:
        return None
    return {**(system or {}), **(user or {})}, system, system_paths if system is not None else [], user is not None


def _starts(fields: dict[str, str], names: list[str]) -> bool:
    """Whether the session starts a file with these fields: xfce4-session starts a file that says
    X-GNOME-Autostart-enabled=false, cinnamon-session does not; Hidden=true stops it in both."""

    if _true(fields.get("Hidden", "")) or not shown_in(fields, names):
        return False
    return is_xfce(names) or fields.get("X-GNOME-Autostart-enabled", "").lower() != "false"


def scan_autostart(system_dir: Path | Sequence[Path], user_dir: Path, names: list[str],
                   lang: str, *, home: Path | None = None) -> list[AutostartItem]:
    """system_dir: the system's autostart folder, or its folders with the first one winning (autostart_dirs). home: the
    home folder of OWN_FLAG's files (the one of user_dir, ~/.config/autostart, when not given)."""

    home = home or user_dir.parent.parent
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
        fields, system, system_paths, in_user = loaded
        if fields.get("Type", "Application") != "Application" or not shown_in(fields, names):
            continue
        hidden = _true(fields.get("Hidden", ""))
        enabled = _starts(fields, names)
        flagged = file_name in OWN_FLAG and enabled and (home / OWN_FLAG[file_name]).exists()
        items.append(
            AutostartItem(
                file_name=file_name,
                name=localized_value(fields, "Name", lang) or Path(file_name).stem,
                comment=localized_value(fields, "Comment", lang),
                icon=fields.get("Icon", ""),
                exec=fields.get("Exec", ""),
                enabled=enabled and not flagged,
                system_path=str(system_paths[0]) if system_paths else "",
                user_path=str(user_dir / file_name) if in_user else "",
                ours=in_user and _true(fields.get(OVERRIDE_KEY, "")),
                no_display=_true(fields.get("NoDisplay", "")),
                condition=(fields.get("AutostartCondition") or fields.get("X-GNOME-Autostart-condition") or "").strip(),
                hidden=hidden,
                hidden_system_paths=tuple(str(path) for path in system_paths[1:]),
                system_enabled=system is not None and _starts(system, names),
                flagged=flagged,
            )
        )
    return items


def is_xfce(names: list[str]) -> bool:
    return "XFCE" in names


# Apps that start at login only when their own setting is on: the autostart file starts them with --autostart and
# they quit at once otherwise. File name -> the GSettings schema and key of that setting.
OWN_SETTING = {"sticky.desktop": ("org.x.sticky", "autostart"),
               "warpinator-autostart.desktop": ("org.x.warpinator.preferences", "autostart")}


# Apps whose own window has a "show at startup" box that writes a file: their switch is that file, so the box and the
# switch always agree. Linux Mint's Welcome Screen says NoDisplay=true, yet it is an app a person may switch off (owner
# check 13/12, by the role rule of 12/12). File name -> the file under the home folder whose presence stops it
# (mintwelcome-launcher runs mintwelcome only without it).
OWN_FLAG = {"mintwelcome.desktop": ".linuxmint/mintwelcome/norun.flag"}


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


# The parts of the system that Linux Mint's Startup Applications or Xfce's Session and Startup show with a switch, as
# if they were apps (owner 12/12: "đâu phải mint là đúng ... biểu tượng bluetooth thì không đúng vì nó là cần mà"):
# switching one off breaks part of the computer. With the entries that say NoDisplay=true (the input method, Cinnamon's
# settings service), they are the page's parts of the system, which have no quick switch; everything else is an app
# that the person or CaramOS put there (Flameshot, Dropbox, Zalo, CopyQ...), with a switch. Some of the names below
# say NoDisplay=true today; they are listed in case a newer package shows them.
# The file name without ".desktop" ("*" matches any end) -> what it does for the computer (ui/startup.py words it).
# Only files that come from the system count: a file of the account's own with no system file under it is the
# person's.
SYSTEM_PARTS: dict[str, str] = {
    # Linux Mint's Startup Applications lists these with a switch.
    "blueman": "bluetooth",                    # blueman-applet: the Bluetooth icon, and pairing a device
    "xapp-sn-watcher": "tray",                 # apps' tray icons (Fcitx, Zalo, Telegram) show through it
    "gnome-keyring-*": "keyring",              # saved passwords, certificates and the SSH key agent
    "print-applet": "printing",                # system-config-printer's print queue icon and printer errors
    "mintupdate": "updates",                   # Update Manager: tells about security updates
    "mintreport": "reports",                   # System Reports: missing language packs, crashed apps
    "nvidia-prime": "graphics",                # NVIDIA or the built-in graphics, on laptops that have both
    # Xfce's Session and Startup lists every file; these are Xfce's own and its helpers.
    "xfsettingsd": "settings",                 # Xfce's settings: theme, fonts, keyboard, screens
    "xiccd": "colour",                         # colour profiles of calibrated screens, through colord
    "xfce4-power-manager": "power",            # battery, sleep, brightness, and the screen lock's timing
    "xfce4-notifyd": "notifications",
    "xfce4-screensaver": "screen-lock",
    "xfce4-*": "desktop",                      # but not those in APPS_NAMED_LIKE_PARTS
    "light-locker": "screen-lock",             # CaramOS Xfce's screen lock
    "xscreensaver": "screen-lock",             # xfce4-session's entry: runs XScreenSaver when it is installed
    # NoDisplay=true on CaramOS 1.5.4.
    "nm-applet": "network",                    # the network icon, and the window that asks for a Wi-Fi password
    "polkit-*": "admin",                       # the window that asks for the password when an app needs root
    "cinnamon-*": "settings",                  # Cinnamon's settings service (csd-*)
    "org.gnome.SettingsDaemon.*": "settings",
    "at-spi-dbus-bus": "accessibility",        # the screen reader and other assistive tools talk through it
    "xdg-user-dirs*": "folders",               # Documents, Downloads, Pictures... in the user's language
    "user-dirs-update-gtk": "folders",
    "im-launch": "typing",
    "org.fcitx.Fcitx5": "typing",
    "caramos-*": "caramos",                    # CaramOS's own: updates, the input method, the lab, the look
    "pulseaudio": "sound",
    "pipewire*": "sound",
    "geoclue-demo-agent": "location",          # lets apps (the night light's sunset time) ask for the location
    "touchegg": "gestures",                    # touchpad gestures
    "spice-vdagent": "virtual-machine",        # in a virtual machine: screen size, copy and paste with the host
}


# Entries that SYSTEM_PARTS's patterns match but the computer does without: Xfce's Tips and Tricks window at login
# (Linux Mint keeps it off) and Xfce's clipboard history, an app like CopyQ.
APPS_NAMED_LIKE_PARTS = ("xfce4-tips-autostart", "xfce4-clipman-plugin-autostart")


def system_role(item: AutostartItem) -> str:
    """What a part of the system that Mint or Xfce lists does for the computer (a value of SYSTEM_PARTS), or ""."""

    stem = item.file_name.removesuffix(".desktop")
    if not item.system_path or stem in APPS_NAMED_LIKE_PARTS:
        return ""
    return next((role for pattern, role in SYSTEM_PARTS.items() if fnmatchcase(stem, pattern)), "")


def is_system_part(item: AutostartItem) -> bool:
    """A part of the system (it has no quick switch), not an app."""

    if item.file_name in OWN_FLAG:
        return False
    return item.no_display or bool(system_role(item))


def is_app(item: AutostartItem) -> bool:
    """An app the person or CaramOS put there (Flameshot, Zalo): the Startup apps page gives it a switch, and
    Installed's "Starts at login" filter counts it when it is on. Not a part of the system, nor a file that runs
    nothing (a bare Hidden=true file over a program this computer does not have)."""

    return bool(item.exec) and not is_system_part(item)


def switched_off(item: AutostartItem) -> bool:
    """The system starts it, but this account's own file switches it off: Linux Mint's switch or remove button,
    Xfce's Session and Startup, or the App Center. Not what the system itself keeps off."""

    return not item.enabled and bool(item.user_path) and bool(item.system_path) and item.system_enabled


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

    apps: list[AutostartItem]      # the apps the person or CaramOS put there (Flameshot), on or off, with a switch
    settings: list[AutostartItem]  # hidden apps that start when their own setting is on (Notes, Warpinator)
    system: list[AutostartItem]    # the parts of the system that start at login (input method, Bluetooth icon), and
                                   # those this account switched off (enabled False: the page turns them back on)


def startup_groups(items: list[AutostartItem], config_home: Path, *, mint: bool = True) -> StartupGroups:
    """By what each entry is (is_system_part), not by whether Linux Mint lists it. mint: an app that is Hidden left
    Linux Mint's Startup Applications (Cinnamon: its remove button); Xfce's Session and Startup lists it, switched
    off."""

    apps, settings, system = [], [], []
    for item in items:
        if is_app(item):
            if not (mint and item.hidden):
                apps.append(item)
        elif not item.exec:
            continue   # runs nothing: a bare Hidden=true file over a program this computer does not have
        elif not file_condition_holds(item, config_home):
            continue   # its condition stops it: done once, or not for this computer
        elif own_setting(item) is not None:
            if item.enabled:
                settings.append(item)
        elif item.enabled or switched_off(item):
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


def set_autostart(item: AutostartItem, enabled: bool, user_dir: Path, names: list[str], *,
                  home: Path | None = None) -> None:
    """Switch an item as the session's own Startup Applications would (the module's docstring). names: the session's
    desktop names (desktop_names). home: the home folder of OWN_FLAG's files (user_dir's, ~/.config/autostart, when
    not given)."""

    if item.file_name in OWN_FLAG:
        # The app's own box: off writes its file, on takes it away, and the autostart file's switch too when that
        # also stops it (Mint's Startup Applications, App Center 1.0 to 1.3).
        flag = (home or user_dir.parent.parent) / OWN_FLAG[item.file_name]
        if not enabled:
            flag.parent.mkdir(parents=True, exist_ok=True)
            flag.touch(mode=0o644)   # an empty file of the account's: rw-r--r--, not the session umask's rw-rw-r--
            return
        flag.unlink(missing_ok=True)
        if item.flagged:
            return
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
