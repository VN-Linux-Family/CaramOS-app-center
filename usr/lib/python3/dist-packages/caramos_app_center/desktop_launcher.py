"""The App Center's launcher on the person's Desktop gets the App Center's own icon.

CaramOS copies the App Center's menu launcher to the Desktop (caramos-ota migration 20261009120000 and
/etc/skel/Desktop). A copy keeps the Icon line it was made with: up to App Center 1.3 that was the CaramOS logo
(Icon=caramos-logo), so after an update the Desktop still showed the logo while the menu and the dock showed the
App Center's icon. The App Center's login autostart (--first-run) runs as the person at every login, before it
decides whether to open the picker; refresh() changes the Icon line of that copy there.

Only a regular file named caramos-app-center.desktop that starts the App Center and still has the old icon is
changed, so a launcher the person edited keeps their icon. Nothing is raised: a Desktop that cannot be read or
written is left as it is.
"""

from __future__ import annotations

import os
import re
from pathlib import Path

LAUNCHER = "caramos-app-center.desktop"
OLD_ICON = "caramos-logo"
ICON = "caramos-app-center"
EXEC = "/usr/bin/caramos-app-center"
MAX_SIZE = 64 * 1024
_USER_DIRS_LINE = re.compile(r'^XDG_DESKTOP_DIR="(.*)"\s*$', re.M)


def desktop_dir(home: Path) -> Path:
    """XDG_DESKTOP_DIR from ~/.config/user-dirs.dirs (a localized name such as "Màn hình nền"), else ~/Desktop."""

    try:
        text = (home / ".config/user-dirs.dirs").read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return home / "Desktop"
    found = _USER_DIRS_LINE.search(text)
    if not found:
        return home / "Desktop"
    value = found.group(1)
    if value.startswith("$HOME/"):
        return home / value[len("$HOME/"):]
    if value.startswith("/"):
        return Path(value)
    return home / "Desktop"


def _is_old_copy(text: str) -> bool:
    lines = text.splitlines()
    return f"Icon={OLD_ICON}" in lines and any(line.split(" ")[0] == f"Exec={EXEC}" for line in lines)


def refresh(home: Path | None = None) -> bool:
    """Change the Icon line of the Desktop copy of the launcher; True when it was changed."""

    home = Path.home() if home is None else home
    path = desktop_dir(home) / LAUNCHER
    try:
        if not path.is_file() or path.is_symlink() or path.stat().st_size > MAX_SIZE:
            return False
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return False
    if not _is_old_copy(text):
        return False
    new = "".join(f"Icon={ICON}\n" if line.rstrip("\r\n") == f"Icon={OLD_ICON}" else line
                  for line in text.splitlines(keepends=True))
    temporary = path.with_name(f".{LAUNCHER}.new")
    try:
        mode = path.stat().st_mode & 0o7777
        temporary.write_text(new, encoding="utf-8")
        os.chmod(temporary, mode)   # Nemo runs a Desktop launcher only when it stays executable
        os.replace(temporary, path)
    except OSError:
        try:
            temporary.unlink()
        except OSError:
            pass
        return False
    return True
