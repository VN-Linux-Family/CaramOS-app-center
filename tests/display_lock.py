"""One test run at a time on an X server. Imported by the test modules that show windows: the first import in a run takes
a lock for the X server of $DISPLAY and keeps it until the run ends; a second run on the same X server waits for it.

Why: without a window manager (Xvnc, Xvfb), a window that GTK shows takes the X server's keyboard focus
(gdk_x11_surface_focus falls back to XSetInputFocus). Two runs on one X server, such as two people or agents using the
same private display, took the focus from each other, so the real-key tests (x11_input.Keyboard) of one run had their
keys go to a window of the other: a different test timed out each time ("timed out" in test_search_view's
WindowSearchTests and test_tiles' click test), and each passed alone. Load alone never did it: with twelve busy cores
and one run, they all passed.

No $DISPLAY (CI's unit tests, the package build): nothing to lock."""

from __future__ import annotations

import fcntl
import os
import re
import sys
import tempfile
import time

_held = None   # the open lock file, for the life of the process


def hold() -> None:
    global _held
    display = os.environ.get("DISPLAY", "")
    if _held is not None or not display:
        return
    name = re.sub(r"[^A-Za-z0-9_.-]", "_", display)
    path = os.path.join(tempfile.gettempdir(), f"caramos-app-center-tests-display{name}.lock")
    handle = open(path, "a+")   # noqa: SIM115 - kept open until the process ends
    try:
        fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        print(f"display_lock: another test run uses DISPLAY={display}; waiting for it to end", file=sys.stderr,
              flush=True)
        started = time.monotonic()
        fcntl.flock(handle, fcntl.LOCK_EX)
        print(f"display_lock: DISPLAY={display} free after {time.monotonic() - started:.0f} s", file=sys.stderr,
              flush=True)
    handle.seek(0)
    handle.truncate()
    handle.write(f"{os.getpid()}\n")
    handle.flush()
    _held = handle


hold()
