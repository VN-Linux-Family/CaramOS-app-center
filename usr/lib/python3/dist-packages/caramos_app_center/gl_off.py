"""Where the App Center draws with cairo (renderer.py), GTK does not load OpenGL at all.

GTK 4.14 sets up OpenGL when it opens the display, even when cairo draws: on X11 it asks EGL for the window's visual,
and EGL loads Mesa's driver and LLVM with it (libgallium, libLLVM, and llvmpipe's threads). Nothing of that draws with
cairo. Measured 2026-12-13 (PSS): an empty libadwaita window took 74 MB with it and 31 MB without; on the 4 GB VM the
App Center's first window took 108 MB before, 53 MB with this and the other changes of that day (37 MB less memory of
its own, the rest Mesa's and LLVM's share). GDK_DEBUG=gl-disable makes GTK skip it.

Only while GTK opens the display (the import of Gtk): GTK reads GDK_DEBUG then. The programs the App Center starts
afterwards (an app's Open button, the helper) get the environment as it was, so a GTK 4 app that shows OpenGL content
(Celluloid) keeps OpenGL. A program apart from this file, since renderer.py must stay the same as caramos-ota's copy.
"""

from __future__ import annotations

from collections.abc import Iterator, MutableMapping
from contextlib import contextmanager

FLAG = "gl-disable"


@contextmanager
def while_gtk_opens(environ: MutableMapping[str, str]) -> Iterator[None]:
    """Around the import of Gtk: no OpenGL when GSK_RENDERER is cairo (renderer.apply or the user's own choice); the
    user's own GDK_DEBUG flags stay, and GDK_DEBUG is as it was afterwards."""

    if environ.get("GSK_RENDERER") != "cairo":
        yield
        return
    old = environ.get("GDK_DEBUG")
    flags = [flag for flag in (old or "").split(",") if flag.strip()]
    environ["GDK_DEBUG"] = ",".join([*flags, FLAG]) if FLAG not in flags else old
    try:
        yield
    finally:
        if old is None:
            environ.pop("GDK_DEBUG", None)
        else:
            environ["GDK_DEBUG"] = old
