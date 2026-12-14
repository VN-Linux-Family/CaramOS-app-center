"""Real input for the GTK tests, through XTEST, with ctypes, libX11 and libXtst only: the window gets the events of a
real click or key, not an emitted signal. Only on an X11 display with XTEST and without a window manager (a test server
such as Xvnc or Xvfb); anywhere else the test skips. On a person's desktop the pointer and the keyboard are theirs."""

from __future__ import annotations

import ctypes
import os
import unittest

import display_lock  # noqa: F401 - one test run at a time on this X server (display_lock.py)

# Xlib's values (X.h).
CURRENT_TIME = 0
POINTER_ROOT = 1
REVERT_TO_PARENT = 2


class _XTest:
    """A connection of its own to the X server of $DISPLAY, or unittest.SkipTest when the test cannot drive it."""

    def __init__(self) -> None:
        import gi

        gi.require_version("Gdk", "4.0")
        from gi.repository import Gdk

        display = Gdk.Display.get_default()
        if display is None or display.__gtype__.name != "GdkX11Display":
            raise unittest.SkipTest("needs X11")
        try:
            self.x11, self.xtst = ctypes.CDLL("libX11.so.6"), ctypes.CDLL("libXtst.so.6")
        except OSError as error:
            raise unittest.SkipTest(f"no XTEST: {error}") from None
        x11, xtst = self.x11, self.xtst
        x11.XOpenDisplay.restype = ctypes.c_void_p
        x11.XOpenDisplay.argtypes = [ctypes.c_char_p]
        x11.XCloseDisplay.argtypes = [ctypes.c_void_p]
        x11.XFlush.argtypes = [ctypes.c_void_p]
        x11.XSync.argtypes = [ctypes.c_void_p, ctypes.c_int]
        x11.XDefaultScreen.argtypes = [ctypes.c_void_p]
        x11.XDefaultRootWindow.restype = ctypes.c_ulong
        x11.XDefaultRootWindow.argtypes = [ctypes.c_void_p]
        x11.XInternAtom.restype = ctypes.c_ulong
        x11.XInternAtom.argtypes = [ctypes.c_void_p, ctypes.c_char_p, ctypes.c_int]
        x11.XGetSelectionOwner.restype = ctypes.c_ulong
        x11.XGetSelectionOwner.argtypes = [ctypes.c_void_p, ctypes.c_ulong]
        x11.XWarpPointer.argtypes = [ctypes.c_void_p, ctypes.c_ulong, ctypes.c_ulong, ctypes.c_int, ctypes.c_int,
                                     ctypes.c_uint, ctypes.c_uint, ctypes.c_int, ctypes.c_int]
        x11.XDisplayWidth.argtypes = x11.XDisplayHeight.argtypes = [ctypes.c_void_p, ctypes.c_int]
        x11.XSetInputFocus.argtypes = [ctypes.c_void_p, ctypes.c_ulong, ctypes.c_int, ctypes.c_ulong]
        x11.XStringToKeysym.restype = ctypes.c_ulong
        x11.XStringToKeysym.argtypes = [ctypes.c_char_p]
        x11.XKeysymToKeycode.restype = ctypes.c_ubyte
        x11.XKeysymToKeycode.argtypes = [ctypes.c_void_p, ctypes.c_ulong]
        xtst.XTestQueryExtension.argtypes = [ctypes.c_void_p] + [ctypes.POINTER(ctypes.c_int)] * 4
        xtst.XTestFakeButtonEvent.argtypes = [ctypes.c_void_p, ctypes.c_uint, ctypes.c_int, ctypes.c_ulong]
        xtst.XTestFakeKeyEvent.argtypes = [ctypes.c_void_p, ctypes.c_uint, ctypes.c_int, ctypes.c_ulong]
        self.display = x11.XOpenDisplay(os.environ["DISPLAY"].encode()) if os.environ.get("DISPLAY") else None
        if not self.display:
            raise unittest.SkipTest("no X11 display")
        self.screen = x11.XDefaultScreen(self.display)
        manager = x11.XInternAtom(self.display, f"WM_S{self.screen}".encode(), 0)
        numbers = [ctypes.c_int() for _ in range(4)]
        why = ""
        if x11.XGetSelectionOwner(self.display, manager):
            why = "a window manager runs: this is a person's desktop"
        elif not xtst.XTestQueryExtension(self.display, *(ctypes.byref(number) for number in numbers)):
            why = "the X server has no XTEST"
        if why:
            x11.XCloseDisplay(self.display)   # nothing was moved, pressed or focused
            self.display = None
            raise unittest.SkipTest(why)

    @staticmethod
    def xid(window) -> int:
        """The X window of a shown GTK window."""

        import gi

        gi.require_version("GdkX11", "4.0")
        from gi.repository import GdkX11

        return GdkX11.X11Surface.get_xid(window.get_surface())

    def close(self) -> None:
        if self.display:
            self.x11.XCloseDisplay(self.display)
            self.display = None


class Pointer(_XTest):
    """The X server's pointer, moved and pressed."""

    def move(self, window, widget, x: float, y: float) -> None:
        """Put the pointer at (x, y) of widget, a widget of window (shown, on an X11 display)."""

        from gi.repository import Graphene

        ok, point = widget.compute_point(window, Graphene.Point().init(x, y))
        assert ok
        dx, dy = window.get_surface_transform()
        self.x11.XWarpPointer(self.display, 0, self.xid(window), 0, 0, 0, 0, round(point.x + dx), round(point.y + dy))
        self.x11.XFlush(self.display)

    def button(self, pressed: bool) -> None:
        self.xtst.XTestFakeButtonEvent(self.display, 1, int(pressed), 0)
        self.x11.XFlush(self.display)

    def close(self) -> None:
        """The button up and the pointer in the far corner, away from the windows of later tests (they open at the
        top left), then the connection closed."""

        if self.display:
            self.button(False)
            x11 = self.x11
            x11.XWarpPointer(self.display, 0, x11.XDefaultRootWindow(self.display), 0, 0, 0, 0,
                             x11.XDisplayWidth(self.display, self.screen) - 1,
                             x11.XDisplayHeight(self.display, self.screen) - 1)
        super().close()


class Keyboard(_XTest):
    """The X server's keyboard, given to one window and typed on."""

    def focus(self, window) -> None:
        """Give window (shown, on an X11 display) the X server's keyboard, as a click on it does under a window
        manager."""

        self.x11.XSetInputFocus(self.display, self.xid(window), REVERT_TO_PARENT, CURRENT_TIME)
        self.x11.XFlush(self.display)

    def type_text(self, text: str) -> None:
        """A press and a release of the key of each character (lowercase letters and digits), all sent before this
        returns, as a person typing very fast: GTK has them all before it handles the first."""

        for char in text:
            assert char.islower() or char.isdigit(), char   # no Shift
            code = self.x11.XKeysymToKeycode(self.display, self.x11.XStringToKeysym(char.encode()))
            assert code, char
            self.xtst.XTestFakeKeyEvent(self.display, code, 1, CURRENT_TIME)
            self.xtst.XTestFakeKeyEvent(self.display, code, 0, CURRENT_TIME)
        self.x11.XSync(self.display, 0)

    def tap(self, name: str) -> None:
        """A press and a release of the key whose X keysym is called name, such as Escape."""

        code = self.x11.XKeysymToKeycode(self.display, self.x11.XStringToKeysym(name.encode()))
        assert code, name
        self.xtst.XTestFakeKeyEvent(self.display, code, 1, CURRENT_TIME)
        self.xtst.XTestFakeKeyEvent(self.display, code, 0, CURRENT_TIME)
        self.x11.XSync(self.display, 0)

    def close(self) -> None:
        """The keyboard back to the window under the pointer, as the X server starts, then the connection closed."""

        if self.display:
            self.x11.XSetInputFocus(self.display, POINTER_ROOT, REVERT_TO_PARENT, CURRENT_TIME)
            self.x11.XFlush(self.display)
        super().close()
