"""Where the App Center draws with cairo (renderer.py), GTK does not load OpenGL at all.

GTK 4.14 sets up OpenGL when it opens the display, even when cairo draws: on X11 it asks EGL for the window's visual,
and EGL loads Mesa's driver and LLVM with it (libgallium, libLLVM, and llvmpipe's threads). Nothing of that draws with
cairo. Measured 2026-12-13 (PSS): an empty libadwaita window took 74 MB with it and 31 MB without; on the 4 GB VM the
App Center's first window took 108 MB before, 53 MB with this and the other changes of that day (37 MB less memory of
its own, the rest Mesa's and LLVM's share). GDK_DEBUG=gl-disable makes GTK skip it; GTK 4.22 (Mint 27) knows
GDK_DISABLE=gl instead. Each GTK passes over the switch it does not know, so both are set.

Only while GTK opens the display (the import of Gtk): GTK reads both then. The programs the App Center starts
afterwards (an app's Open button, the helper) get the environment as it was, so a GTK 4 app that shows OpenGL content
(Celluloid) keeps OpenGL. A program apart from this file, since renderer.py must stay the same as caramos-ota's copy.
"""

from __future__ import annotations

from collections.abc import Iterator, MutableMapping
from contextlib import contextmanager

# The variable, and the flag in it, of GTK 4.14 and of GTK 4.22.
SWITCHES = {"GDK_DEBUG": "gl-disable", "GDK_DISABLE": "gl"}


def _with_flag(value: str | None, flag: str) -> str:
    """The user's own flags, and this one."""

    flags = [each for each in (value or "").split(",") if each.strip()]
    return ",".join(flags if flag in flags else [*flags, flag])


@contextmanager
def while_gtk_opens(environ: MutableMapping[str, str]) -> Iterator[None]:
    """Around the import of Gtk: no OpenGL when GSK_RENDERER is cairo (renderer.apply or the user's own choice); the
    user's own flags stay, and both variables are as they were afterwards."""

    if environ.get("GSK_RENDERER") != "cairo":
        yield
        return
    before = {name: environ.get(name) for name in SWITCHES}
    environ.update({name: _with_flag(before[name], flag) for name, flag in SWITCHES.items()})
    try:
        yield
    finally:
        for name, value in before.items():
            if value is None:
                environ.pop(name, None)
            else:
                environ[name] = value
