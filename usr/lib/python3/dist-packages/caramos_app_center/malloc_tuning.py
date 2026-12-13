"""Memory the App Center freed goes back to the system (glibc's malloc).

GTK, cairo and gdk-pixbuf allocate with malloc. glibc keeps what is freed for later, in one heap per thread that
allocated (up to 8 per CPU), and lets a big block that was freed raise the size below which it keeps blocks: after a
screenshot or a page of tiles was freed, the next ones came from the heaps and stayed there. Measured on the 4 GB VM
(2026-12-13), after visiting every section and 40 searches: 158 MB free inside malloc's heaps, given back by one
malloc_trim(0); the App Center showed 385 MB, 277 MB after it.

So, before any thread starts: two heaps at most, blocks of 128 KiB and more straight from the system (they go back to
it when freed), and the top of a heap handed back from 128 KiB free. And when a page, a list of results or an app's
page was let go, malloc_trim a moment later (release_soon). Nothing here on a system without glibc.
"""

from __future__ import annotations

import ctypes
import ctypes.util

# mallopt's parameters (malloc.h).
M_TRIM_THRESHOLD = -1
M_MMAP_THRESHOLD = -3
M_ARENA_MAX = -8
ARENA_MAX = 2
MMAP_THRESHOLD = 128 * 1024
TRIM_THRESHOLD = 128 * 1024
# How long after the last release_soon() the heaps are trimmed: a burst of changes (typing a search) trims once.
RELEASE_DELAY_MS = 1500

_libc = None


def libc():
    """glibc, or None (another C library, or none found)."""

    global _libc
    if _libc is None:
        try:
            found = ctypes.CDLL(ctypes.util.find_library("c") or "libc.so.6")
            found.mallopt  # noqa: B018 - glibc has both; musl has neither
            found.malloc_trim  # noqa: B018
        except (OSError, AttributeError):
            found = False
        _libc = found
    return _libc or None


def tune() -> bool:
    """Set malloc up as the module says; call it before any thread starts. False without glibc."""

    lib = libc()
    if lib is None:
        return False
    for parameter, value in ((M_ARENA_MAX, ARENA_MAX), (M_MMAP_THRESHOLD, MMAP_THRESHOLD),
                             (M_TRIM_THRESHOLD, TRIM_THRESHOLD)):
        lib.mallopt(ctypes.c_int(parameter), ctypes.c_int(value))
    return True


def release() -> None:
    """Give the free memory inside malloc's heaps back to the system now."""

    lib = libc()
    if lib is not None:
        lib.malloc_trim(ctypes.c_size_t(0))


class Releaser:
    """release() once, RELEASE_DELAY_MS after the last of a burst of soon() calls (in the GLib main loop)."""

    def __init__(self, timeout_add=None, source_remove=None, delay_ms: int = RELEASE_DELAY_MS) -> None:
        if timeout_add is None or source_remove is None:
            from gi.repository import GLib

            timeout_add, source_remove = GLib.timeout_add, GLib.source_remove
        self._timeout_add, self._source_remove = timeout_add, source_remove
        self._delay = delay_ms
        self._source = 0

    def soon(self) -> None:
        if self._source:
            self._source_remove(self._source)
        self._source = self._timeout_add(self._delay, self._fire)

    def _fire(self) -> bool:
        self._source = 0
        release()
        return False


_releaser: Releaser | None = None


def release_soon() -> None:
    """Something big was let go (a section's page, a list of results, an app's page): trim in a moment."""

    global _releaser
    if _releaser is None:
        _releaser = Releaser()
    _releaser.soon()
