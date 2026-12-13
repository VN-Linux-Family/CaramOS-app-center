"""IconLoader: icons fetched on a pool, decoded at the size shown, kept in memory while the newest two draws of Find apps
ask for them (ui/icons.py). Needs the display
only for the main loop; pictures are written into a temporary folder."""

from __future__ import annotations

import os
import tempfile
import threading
import time
import unittest
from pathlib import Path

NEEDS_DISPLAY = unittest.skipUnless(os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY"), "needs a display")


def pump(condition, seconds: float = 10.0) -> bool:
    from gi.repository import GLib

    context = GLib.MainContext.default()
    deadline = time.monotonic() + seconds
    while not condition() and time.monotonic() < deadline:
        context.iteration(False)
        time.sleep(0.005)
    return bool(condition())


def settle(seconds: float = 0.3) -> None:
    from gi.repository import GLib

    context = GLib.MainContext.default()
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        context.iteration(False)
        time.sleep(0.005)


@NEEDS_DISPLAY
class IconLoaderTests(unittest.TestCase):
    def setUp(self) -> None:
        import gi

        gi.require_version("Gdk", "4.0")
        from caramos_app_center.ui.icons import IconLoader

        self.IconLoader = IconLoader
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)
        self.fetched: list[str] = []
        self.files: dict[str, Path | None] = {}
        self.lock = threading.Lock()
        # A fetch of a url in hold waits for its event (a slow download); fetching says that one has started.
        self.hold: dict[str, threading.Event] = {}
        self.fetching = threading.Event()

    def loader(self, **kwargs):
        def fetch(url):
            with self.lock:
                self.fetched.append(url)
            if url in self.hold:
                self.fetching.set()
                self.hold[url].wait(10)
            return self.files.get(url)

        loader = self.IconLoader(fetch, **kwargs)
        self.addCleanup(loader.close)
        return loader

    def picture(self, name: str, side: int = 256) -> Path:
        from gi.repository import GdkPixbuf

        pixbuf = GdkPixbuf.Pixbuf.new(GdkPixbuf.Colorspace.RGB, True, 8, side, side)
        pixbuf.fill(0x2B6A44FF)
        path = self.folder / name
        pixbuf.savev(str(path), "png", [], [])
        self.files[name] = path
        return path

    def get(self, loader, url: str, size: int = 48, scale: int = 1, draw: int | None = None):
        got: list = []
        loader.load(url, size, scale, got.append, draw=draw)
        pump(lambda: got)
        return got

    def test_an_icon_is_decoded_once_per_size(self) -> None:
        self.picture("a")
        loader = self.loader()
        draw = loader.new_draw()
        self.assertEqual(1, len(self.get(loader, "a", draw=draw)))
        again: list = []
        loader.load("a", 48, 1, again.append, draw=loader.new_draw())   # the list drawn again
        self.assertEqual(1, len(again))   # in the call
        self.assertEqual(["a"], self.fetched)

    def test_icons_of_older_lists_are_let_go(self) -> None:
        """Owner 13/12: RAM holds what is on screen. Once two newer lists were drawn without an icon, it is read again
        from the disk cache when a list shows it."""

        for name in "abc":
            self.picture(name)
        loader = self.loader()
        first = loader.new_draw()
        self.get(loader, "a", draw=first)
        self.get(loader, "b", draw=first)
        self.get(loader, "b", draw=loader.new_draw())   # the next list shows b again
        self.get(loader, "c", draw=loader.new_draw())   # the list on screen: c
        self.assertEqual(["a", "b", "c"], self.fetched)
        again: list = []
        loader.load("c", 48, 1, again.append, draw=loader.new_draw())
        self.assertEqual(1, len(again))   # c: on the list before
        self.get(loader, "b", draw=loader.new_draw())
        self.get(loader, "a", draw=loader.new_draw())
        self.assertEqual(["a", "b", "c", "b", "a"], self.fetched)   # older lists' icons: read again

    def test_the_icon_of_an_app_page_is_not_kept(self) -> None:
        self.picture("p")
        loader = self.loader()
        self.get(loader, "p")
        self.get(loader, "p")
        self.assertEqual(["p", "p"], self.fetched)

    def test_icons_are_decoded_at_the_size_shown(self) -> None:
        self.picture("a")
        texture = self.get(self.loader(), "a", 48, 2)[0]
        self.assertEqual((96, 96), (texture.get_width(), texture.get_height()))

    def test_at_most_keep_icons_are_kept(self) -> None:
        for name in "abc":
            self.picture(name)
        loader = self.loader(keep=2)
        draw = loader.new_draw()
        for name in "abac":
            self.get(loader, name, draw=draw)
        self.assertEqual(["a", "b", "c"], self.fetched)
        again: list = []
        loader.load("a", 48, 1, again.append, draw=draw)
        self.assertEqual(1, len(again))   # kept
        self.get(loader, "b", draw=draw)
        self.assertEqual(["a", "b", "c", "b"], self.fetched)   # dropped, fetched again

    def test_icons_are_fetched_in_the_order_asked(self) -> None:
        for name in "abc":
            self.picture(name)
        loader = self.loader(workers=1)
        got: list = []
        for name in "abc":
            loader.load(name, 48, 1, got.append)
        pump(lambda: len(got) == 3)
        self.assertEqual(["a", "b", "c"], self.fetched)

    def test_two_loads_while_fetching_make_one_fetch(self) -> None:
        self.picture("a")
        loader = self.loader()
        got: list = []
        loader.load("a", 48, 1, got.append)
        loader.load("a", 48, 1, got.append)
        pump(lambda: len(got) == 2)
        self.assertEqual(["a"], self.fetched)

    def test_a_missing_icon_calls_nothing(self) -> None:
        loader = self.loader()
        got: list = []
        loader.load("gone", 48, 1, got.append)
        pump(lambda: self.fetched)
        settle()
        self.assertEqual([], got)

    def test_a_broken_picture_calls_nothing(self) -> None:
        bad = self.folder / "bad"
        bad.write_bytes(b"<html>not an image</html>")
        self.files["bad"] = bad
        loader = self.loader()
        got: list = []
        loader.load("bad", 48, 1, got.append)
        pump(lambda: self.fetched)
        settle()
        self.assertEqual([], got)

    def test_a_picture_too_big_keeps_the_generic_icon(self) -> None:
        from unittest.mock import patch

        from gi.repository import GdkPixbuf

        self.picture("a", 16)
        loader = self.loader()
        got: list = []
        with patch.object(GdkPixbuf.Pixbuf, "get_file_info", lambda path: ("png", 5000, 5000)):
            loader.load("a", 48, 1, got.append)
            pump(lambda: self.fetched)
            settle()
        self.assertEqual([], got)

    def test_icons_only_an_older_draw_asked_for_are_not_fetched(self) -> None:
        for name in "abcdp":
            self.picture(name)
        self.hold["a"] = threading.Event()
        loader = self.loader(workers=1)
        got: list[str] = []

        def load(name: str, draw: int | None) -> None:
            loader.load(name, 48, 1, lambda texture: got.append(name), draw=draw)

        first = loader.new_draw()
        for name in "abc":
            load(name, first)
        load("p", None)   # an app's page: outside the draws
        pump(self.fetching.is_set)   # "a" is downloading; the others wait their turn
        second = loader.new_draw()   # a new search: its tiles are "c" and "d"
        load("c", second)
        load("d", second)
        self.hold["a"].set()
        pump(lambda: {"a", "c", "d", "p"} <= set(got))
        settle()
        # "a" had started; "b" only the first draw wanted; "c", asked again, kept its place before "p" and "d".
        self.assertEqual(["a", "c", "p", "d"], self.fetched)
        self.assertNotIn("b", got)
        self.assertEqual(1, len(self.get(loader, "b")))   # asked again later, it comes
        self.assertEqual(["a", "c", "p", "d", "b"], self.fetched)


if __name__ == "__main__":
    unittest.main()
