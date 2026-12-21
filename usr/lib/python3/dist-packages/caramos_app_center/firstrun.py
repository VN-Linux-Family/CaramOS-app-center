"""When the first-run app picker shows up.

On systems started or installed from a CaramOS ISO that enables it (/etc/caramos-app-center/first-run
comes from the ISO overlay), once per user: in the live session from the USB (its home is in RAM, so
every boot of the USB shows it again) and at the first login after installing. Machines that get the
App Center through an OTA update only get the menu entry and the Desktop launcher.
"""

from __future__ import annotations

import os
import time
from pathlib import Path

ENABLE_FLAG = Path("/etc/caramos-app-center/first-run")
PROC_CMDLINE = Path("/proc/cmdline")
MARKER_NAME = "first-run-done"
# CaramOS's Tùy biến asks "Bạn quen dùng máy nào?" at a new account's first login (caramos-customize --first-run,
# from 2 s). While it is open its process id is in this file of $XDG_RUNTIME_DIR, and the picker waits: one window at
# a time. ~/.config/caramos/look/first-run is its mark (from /etc/skel), there until it closes. It asks on both
# editions, Cinnamon and Xfce.
LOOK_CHOOSER = "caramos-look-first-run"
LOOK_MARK = Path(".config/caramos/look/first-run")
LOOK_DESKTOPS = ("X-Cinnamon", "XFCE")  # where the chooser opens
LOOK_START_WAIT = 20  # seconds, at most, for a chooser that has its mark but is not up yet (a slow first login)


def marker_path(home: Path) -> Path:
    return home / ".config" / "caramos-app-center" / MARKER_NAME


def is_live_session(cmdline: Path = PROC_CMDLINE) -> bool:
    try:
        return "boot=casper" in cmdline.read_text(encoding="utf-8").split()
    except OSError:
        return False


def should_run(
    *,
    home: Path | None = None,
    uid: int | None = None,
    flag: Path = ENABLE_FLAG,
    cmdline: Path = PROC_CMDLINE,
) -> bool:
    home = Path.home() if home is None else home
    uid = os.getuid() if uid is None else uid
    # The CaramOS live user is uid 1000, but casper's default live user is uid 999; installed systems
    # start desktop users at 1000.
    first_user_uid = 999 if is_live_session(cmdline) else 1000
    if uid < first_user_uid or not flag.exists():
        return False
    return not marker_path(home).exists()


def closing_marks_done(page: str) -> bool:
    """Whether closing the first-run window (Later, or the window's close button) on this page means it is done.

    The picker shows itself once per user: whoever closes it is told where to find the App Center again, and it
    does not come back at every login (a computer lab whose students log in automatically saw it at every start).
    Only the "No Internet connection" page asks again at the next login, as it says: it could not show any app.
    """

    return page != "offline"


def mark_done(home: Path | None = None) -> None:
    marker = marker_path(Path.home() if home is None else home)
    marker.parent.mkdir(parents=True, exist_ok=True)
    marker.touch()


def look_chooser_open(runtime_dir: Path | None = None, proc: Path = Path("/proc")) -> bool:
    """Whether Tùy biến's first-login chooser is open: its file names a running caramos-customize."""
    runtime = runtime_dir or Path(os.environ.get("XDG_RUNTIME_DIR") or f"/run/user/{os.getuid()}")
    try:
        pid = int((runtime / LOOK_CHOOSER).read_text(encoding="utf-8").strip())
        return b"customize" in (proc / str(pid) / "cmdline").read_bytes()
    except (OSError, ValueError):
        return False


def wait_for_look_chooser(
    *,
    home: Path | None = None,
    runtime_dir: Path | None = None,
    proc: Path = Path("/proc"),
    desktop: str | None = None,
    sleep=time.sleep,
    clock=time.monotonic,
) -> None:
    """Before the picker shows at first login: wait while Tùy biến asks which look to use (Cinnamon and Xfce)."""
    desktop = os.environ.get("XDG_CURRENT_DESKTOP", "") if desktop is None else desktop
    if not set(LOOK_DESKTOPS) & set(desktop.split(":")):
        return
    mark = (Path.home() if home is None else home) / LOOK_MARK
    start = clock()
    # No cap while it is open: since CaramOS 1.6.0 the window is the welcome (Driver Check, then the look), which may
    # install a driver or wait for a person to read; the process ending ends the wait.
    while True:
        if look_chooser_open(runtime_dir, proc):
            sleep(1)
        elif mark.exists() and clock() - start < LOOK_START_WAIT:
            sleep(1)
        else:
            return
