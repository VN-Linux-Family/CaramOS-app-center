"""The app tiles of Find apps (ui/tiles.py). GTK tests skip without a display. Tests run without a .mo file, so they
assert the English msgids."""

from __future__ import annotations

import ctypes
import os
import time
import unittest

NEEDS_DISPLAY = unittest.skipUnless(os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY"), "needs a display")


def wait_for(condition, seconds: float = 10.0) -> None:
    from gi.repository import GLib

    context = GLib.MainContext.default()
    deadline = time.monotonic() + seconds
    while not condition():
        if time.monotonic() > deadline:
            raise AssertionError("timed out")
        if not context.iteration(False):
            time.sleep(0.01)


class Pointer:
    """The X server's pointer, moved and pressed through XTEST: the window gets the events of a real click, not an
    emitted signal. Only on a display without a window manager (a test server such as Xvnc or Xvfb): on a person's
    desktop the pointer is theirs."""

    def __init__(self) -> None:
        try:
            self.x11, self.xtst = ctypes.CDLL("libX11.so.6"), ctypes.CDLL("libXtst.so.6")
        except OSError as error:
            raise unittest.SkipTest(f"no XTEST: {error}") from None
        x11, xtst = self.x11, self.xtst
        x11.XOpenDisplay.restype = ctypes.c_void_p
        x11.XOpenDisplay.argtypes = [ctypes.c_char_p]
        x11.XCloseDisplay.argtypes = [ctypes.c_void_p]
        x11.XFlush.argtypes = [ctypes.c_void_p]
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
        xtst.XTestQueryExtension.argtypes = [ctypes.c_void_p] + [ctypes.POINTER(ctypes.c_int)] * 4
        xtst.XTestFakeButtonEvent.argtypes = [ctypes.c_void_p, ctypes.c_uint, ctypes.c_int, ctypes.c_ulong]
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
            x11.XCloseDisplay(self.display)   # nothing was moved or pressed
            self.display = None
            raise unittest.SkipTest(why)

    def move(self, window, widget, x: float, y: float) -> None:
        """Put the pointer at (x, y) of widget, a widget of window (shown, on an X11 display)."""

        import gi

        gi.require_version("GdkX11", "4.0")
        from gi.repository import GdkX11, Graphene

        ok, point = widget.compute_point(window, Graphene.Point().init(x, y))
        assert ok
        dx, dy = window.get_surface_transform()
        xid = GdkX11.X11Surface.get_xid(window.get_surface())
        self.x11.XWarpPointer(self.display, 0, xid, 0, 0, 0, 0, round(point.x + dx), round(point.y + dy))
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
            x11.XCloseDisplay(self.display)
            self.display = None


@NEEDS_DISPLAY
class TileTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        import gi

        gi.require_version("Gtk", "4.0")
        gi.require_version("Adw", "1")
        from gi.repository import Adw, Gtk

        if not Gtk.init_check():
            raise unittest.SkipTest("no display")
        Adw.init()
        cls.Gtk = Gtk

    def widgets(self, widget, kind) -> list:
        found = [widget] if isinstance(widget, kind) else []
        child = widget.get_first_child()
        while child is not None:
            found += self.widgets(child, kind)
            child = child.get_next_sibling()
        return found

    def labels(self, widget) -> list[str]:
        return [label.get_label() for label in self.widgets(widget, self.Gtk.Label)]

    def buttons(self, widget) -> list[str]:
        return [button.get_label() for button in self.widgets(widget, self.Gtk.Button) if button.get_label()]

    def tile(self, name: str = "Krita", summary: str = "Paint.", **kwargs):
        from caramos_app_center.ui.tiles import AppTile

        values = dict(on_open=lambda: None, on_install=lambda: None, installed=False, job=None)
        values.update(kwargs)
        return AppTile(name, summary, **values)

    def grid_of(self, tiles):
        from caramos_app_center.ui.tiles import TileGrid

        grid = TileGrid()
        for tile in tiles:
            grid.append(tile)
        return grid

    def columns(self, grid, width: int) -> int:
        grid.measure(self.Gtk.Orientation.HORIZONTAL, -1)
        _min, height, _a, _b = grid.measure(self.Gtk.Orientation.VERTICAL, width)
        grid.allocate(width, height, -1, None)
        xs = set()
        child = grid.get_first_child()
        while child is not None:
            xs.add(round(child.compute_bounds(grid)[1].get_x()))
            child = child.get_next_sibling()
        return len(xs)

    def test_tiles_make_one_two_or_three_columns(self) -> None:
        grid = self.grid_of([self.tile(f"App {n}") for n in range(6)])
        self.assertEqual([1, 2, 3], [self.columns(grid, width) for width in (700, 800, 1150)])

    def test_a_long_name_and_summary_do_not_widen_the_tile(self) -> None:
        plain = self.tile("Krita", "Paint.")
        long = self.tile("A very long application name " * 4, "A very long summary of what it does " * 6,
                         url="https://example.org/download", installable=False)
        widths = [t.measure(self.Gtk.Orientation.HORIZONTAL, -1)[1] for t in (plain, long)]
        self.assertEqual([360, 360], widths)

    def test_a_tile_shows_progress_in_place_of_its_button(self) -> None:
        from caramos_app_center.ui.common import JobProgress

        tile = self.tile()
        self.assertIn("Install", self.buttons(tile))
        tile.set_state(False, ("install", 40))
        bars = self.widgets(tile, JobProgress)
        self.assertEqual(1, len(bars))
        self.assertIn("Installing… 40%", self.labels(tile))
        self.assertNotIn("Install", self.buttons(tile))
        tile.set_state(False, ("install", 55))
        self.assertIn("Installing… 55%", self.labels(tile))
        tile.set_state(True, None)
        self.assertIn("Installed", self.labels(tile))
        self.assertEqual([], self.widgets(tile, JobProgress))
        self.assertEqual([], self.buttons(tile))

    def test_a_tile_without_a_flatpak_offers_the_download_page(self) -> None:
        tile = self.tile(installable=False, url="https://example.org/d")
        self.assertEqual(["Open the download page"], self.buttons(tile))

    def test_a_tile_opens_its_page_from_the_keyboard(self) -> None:
        opened: list[str] = []
        tile = self.tile(on_open=lambda: opened.append("open"))
        grid = self.grid_of([tile])
        tile.emit("activate")   # what Enter does
        self.assertEqual(["open"], opened)
        tile.emit("activate")
        self.assertEqual(["open", "open"], opened)

    def test_the_install_button_installs(self) -> None:
        calls: list[str] = []
        tile = self.tile(on_install=lambda: calls.append("install"))
        button = self.widgets(tile, self.Gtk.Button)[0]
        button.emit("clicked")
        self.assertEqual(["install"], calls)

    def test_a_click_on_a_tiles_install_button_does_not_open_the_apps_page(self) -> None:
        from gi.repository import Gdk

        if Gdk.Display.get_default().__gtype__.name != "GdkX11Display":
            self.skipTest("needs X11")
        pointer = Pointer()
        self.addCleanup(pointer.close)
        calls: list[str] = []
        tile = self.tile("Zed", "An editor.", on_open=lambda: calls.append("open"),
                         on_install=lambda: calls.append("install"))
        window = self.Gtk.Window(default_width=500, default_height=200)
        window.set_child(self.grid_of([tile]))
        self.addCleanup(window.destroy)
        window.present()
        wait_for(lambda: window.get_surface().get_mapped() and tile.get_width() > 0)
        button = self.widgets(tile, self.Gtk.Button)[0]

        def click(widget, x: float, y: float) -> None:
            pointer.move(window, widget, x, y)
            wait_for(lambda: widget.get_state_flags() & self.Gtk.StateFlags.PRELIGHT)
            pointer.button(True)
            pointer.button(False)

        click(button, button.get_width() / 2, button.get_height() / 2)
        wait_for(lambda: calls)
        self.assertEqual(["install"], calls)   # the tile heard the same press and release: it did not open
        click(tile, 80, tile.get_height() / 2)   # on the name: the app's page
        wait_for(lambda: len(calls) == 2)
        self.assertEqual(["install", "open"], calls)


if __name__ == "__main__":
    unittest.main()
