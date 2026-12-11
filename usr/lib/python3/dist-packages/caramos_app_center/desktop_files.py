"""Launchers (.desktop files) and autostart entries, read without GTK.

The classifier groups installed software by its launchers, and the UI switches autostart per user through
`set_autostart`. `configparser` mangles localized keys (`Name[vi]`), so the files are read with a small line reader.

Launchers come from the user's and the system's application directories (user first: the same desktop id in a
higher directory hides the lower one, and a `Hidden=true` file deletes the launcher). `NoDisplay`, `Hidden`, `TryExec`,
`OnlyShowIn` and `NotShowIn` are respected for the running session (`XDG_CURRENT_DESKTOP`; in Cinnamon, the way Cinnamon
itself reads them: see `desktop_names` and `shown_in`).

Turning autostart off writes `<user_dir>/<same file name>` with `Hidden=true` (Cinnamon and Xfce both read it) and
`X-GNOME-Autostart-enabled=false` (Cinnamon also reads it), plus a marker key so turning it on again knows whether the
file is ours to delete or the user's own to keep.
"""

from __future__ import annotations

import os
import shlex
import shutil
import tempfile
from collections.abc import Mapping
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
    # NoDisplay=true: the app's own setting decides whether it starts (Warpinator, Notes); Linux Mint's Startup
    # Applications does not list it, and neither does the App Center's "Starts at login".
    no_display: bool = False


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


def localized_value(fields: dict[str, str], key: str, lang: str) -> str:
    """`key[vi_VN]`, then `key[vi]`, then `key`."""

    lang = lang.split(".")[0].split("@")[0]
    for candidate in dict.fromkeys((lang, lang.split("_")[0])):
        if candidate and (value := fields.get(f"{key}[{candidate}]")):
            return value
    return fields.get(key, "")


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


def _autostart_fields(system_dir: Path, user_dir: Path, file_name: str) -> tuple[dict[str, str], bool, bool] | None:
    system = _read(system_dir / file_name) if (system_dir / file_name).is_file() else None
    user = _read(user_dir / file_name) if (user_dir / file_name).is_file() else None
    if system is None and user is None:
        return None
    return {**(system or {}), **(user or {})}, system is not None, user is not None


def scan_autostart(system_dir: Path, user_dir: Path, names: list[str], lang: str) -> list[AutostartItem]:
    file_names: set[str] = set()
    for base in (system_dir, user_dir):
        try:
            file_names.update(path.name for path in base.glob("*.desktop"))
        except OSError:
            pass
    items: list[AutostartItem] = []
    for file_name in sorted(file_names):
        loaded = _autostart_fields(system_dir, user_dir, file_name)
        if loaded is None:
            continue
        fields, in_system, in_user = loaded
        if fields.get("Type", "Application") != "Application" or not shown_in(fields, names):
            continue
        enabled = not _true(fields.get("Hidden", "")) and fields.get("X-GNOME-Autostart-enabled", "").lower() != "false"
        items.append(
            AutostartItem(
                file_name=file_name,
                name=localized_value(fields, "Name", lang) or Path(file_name).stem,
                comment=localized_value(fields, "Comment", lang),
                icon=fields.get("Icon", ""),
                exec=fields.get("Exec", ""),
                enabled=enabled,
                system_path=str(system_dir / file_name) if in_system else "",
                user_path=str(user_dir / file_name) if in_user else "",
                ours=in_user and _true(fields.get(OVERRIDE_KEY, "")),
                no_display=_true(fields.get("NoDisplay", "")),
            )
        )
    return items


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


def set_autostart(item: AutostartItem, enabled: bool, user_dir: Path) -> None:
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
    fields["Hidden"] = "false" if enabled else "true"
    fields["X-GNOME-Autostart-enabled"] = "true" if enabled else "false"
    if item.ours or not target.is_file():
        fields[OVERRIDE_KEY] = "true"  # a file we create (or already made) is ours to delete later
    fields.setdefault("Type", "Application")
    body = "".join(f"{key}={value}\n" for key, value in fields.items())
    _write_atomic(target, f"{_ENTRY_GROUP}\n{body}")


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
