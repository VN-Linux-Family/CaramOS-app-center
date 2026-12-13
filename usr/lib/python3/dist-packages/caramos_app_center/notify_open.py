"""The notification that an app is installed, with an Open button (owner check 13/12), when the App Center's window was
closed during the install: the App Center quits then, so this small process of its own shows the notification
(notify-send, which waits for the click) and opens the app if asked. Run as
`python3 -m caramos_app_center.notify_open TITLE BODY DESKTOP_ID` (ui/window.py _notify_with_open). Without GTK.
"""

from __future__ import annotations

import shutil
import subprocess
import sys
from collections.abc import Callable

WAIT = 12 * 60 * 60   # notify-send waits until the notification is clicked or closed
# How long the notification stays on screen, for the daemons that take the program's word (xfce4-notifyd lets it
# override its own 5-10 s; round 2: Open was gone before it could be clicked). Cinnamon keeps it in its tray list.
EXPIRE_MS = 60 * 1000


def launch(desktop_id: str) -> bool:
    """Open the app as the window's Open does: what it prints goes to its file of app_logs (Report this app)."""

    import gi

    gi.require_version("Gio", "2.0")
    from gi.repository import Gio, GLib

    from . import app_logs

    try:
        info = Gio.DesktopAppInfo.new(desktop_id)
    except TypeError:
        return False
    if info is None:
        return False
    try:
        with app_logs.launch_output(desktop_id) as fd:
            return info.launch_uris_as_manager_with_fds([], None, GLib.SpawnFlags.SEARCH_PATH, None, None, None, None,
                                                        -1, fd, fd)
    except (OSError, GLib.Error):
        try:
            return info.launch([], None)
        except GLib.Error:
            return False


def main(argv: list[str], *, run: Callable[..., subprocess.CompletedProcess] = subprocess.run,
         opener: Callable[[str], bool] = launch) -> int:
    if len(argv) != 3:
        return 2
    title, body, desktop_id = argv
    tool = shutil.which("notify-send")
    if tool is None:
        return 0
    from .i18n import _

    try:
        result = run([tool, "--app-name", _("CaramOS App Center"), "--icon", "caramos-app-center",
                      "--urgency", "normal", "--expire-time", str(EXPIRE_MS),
                      "--action", "open=" + _("Open"), "--wait", title, body],
                     capture_output=True, text=True, timeout=WAIT)
    except (OSError, subprocess.SubprocessError):
        return 0
    if result.stdout.strip() == "open":
        opener(desktop_id)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
