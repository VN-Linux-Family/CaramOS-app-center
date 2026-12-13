"""Icons of the apps site: fetched and decoded on a small pool of threads, at the size they are shown. The pictures live
in the disk cache (AppsApi.icon_file); in memory stay only the icons of the newest two draws of Find apps, so the list on
screen draws again without decoding anything, and nothing of the lists before (owner 13/12: RAM holds what is on screen).
An app's page holds its own icon while it is open.

Each time Find apps draws its tiles it starts a new draw (new_draw), and its tiles ask for their icons with that draw's
number. An icon that only older draws asked for, and that has not started, is not fetched: a new search or category
does not wait behind the downloads of the page before it. An icon asked for outside the draws (an app's page) always
comes."""

from __future__ import annotations

import math
from collections import OrderedDict
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import gi

gi.require_version("Gdk", "4.0")
from gi.repository import Gdk, GdkPixbuf, GLib  # noqa: E402

from .common import picture_fits  # noqa: E402


class IconLoader:
    """load() and new_draw() are called in the main loop and so is every on_ready. The fetch and the decode run in the
    pool."""

    def __init__(self, fetch: Callable[[str], Path | None], *, workers: int = 6, keep: int = 500) -> None:
        """fetch: AppsApi.icon_file (it blocks: the download into the disk cache, or the cached file). keep: the most
        icons kept, whatever the draws."""

        self._fetch = fetch
        self._keep = keep
        self._pool = ThreadPoolExecutor(max_workers=workers, thread_name_prefix="icons")
        self._textures: OrderedDict[tuple[str, int], Gdk.Texture] = OrderedDict()
        # For each icon a draw asked for, the newest draw that did: kept while that draw is one of the newest two.
        self._drawn: dict[tuple[str, int], int] = {}
        self._waiting: dict[tuple[str, int], list[Callable[[Gdk.Texture], None]]] = {}
        # For each waiting icon, the newest draw that asked for it (math.inf when something outside the draws did).
        # The pool reads it when an icon's turn comes; only the main loop changes it.
        self._asked: dict[tuple[str, int], float] = {}
        self._draw = 0

    def new_draw(self) -> int:
        """A list of icons is drawn again: the number its loads give (load's draw)."""

        self._draw += 1
        for key in [key for key, drawn in self._drawn.items() if drawn < self._draw - 1]:
            del self._drawn[key]
            self._textures.pop(key, None)
        return self._draw

    def load(self, url: str, size: int, scale: int, on_ready: Callable[[Gdk.Texture], None], *,
             draw: int | None = None) -> None:
        """Give on_ready the texture of the icon at url, size * scale pixels on the longer side: at once when it is
        kept, later when it arrives. A missing, refused, broken or too big picture calls nothing. draw: the number
        new_draw gave the list asking; once a newer list is drawn, an icon only older lists asked for is not fetched
        unless it has started, and its on_ready is dropped. Without it (an app's page) the icon always comes."""

        pixels = max(1, size * scale)
        key = (url, pixels)
        if draw is not None:
            self._drawn[key] = max(draw, self._drawn.get(key, draw))
        texture = self._textures.get(key)
        if texture is not None:
            self._textures.move_to_end(key)
            on_ready(texture)
            return
        asked = math.inf if draw is None else draw
        if key in self._waiting:
            self._waiting[key].append(on_ready)
            self._asked[key] = max(self._asked[key], asked)   # asked again: it keeps its place in the queue
            return
        self._waiting[key] = [on_ready]
        self._asked[key] = asked
        self._submit(key)

    def close(self) -> None:
        self._pool.shutdown(wait=False, cancel_futures=True)

    def _submit(self, key: tuple[str, int]) -> None:
        try:
            self._pool.submit(self._work, key)
        except RuntimeError:   # closed
            self._waiting.pop(key, None)
            self._asked.pop(key, None)

    def _work(self, key: tuple[str, int]) -> None:
        if self._asked.get(key, math.inf) < self._draw:
            GLib.idle_add(self._skipped, key)   # only older lists want it: not fetched
            return
        url, pixels = key
        pixbuf = None
        try:
            path = self._fetch(url)
            if path is not None and picture_fits(str(path)):
                pixbuf = GdkPixbuf.Pixbuf.new_from_file_at_scale(str(path), pixels, pixels, True)
        except Exception:   # an icon that cannot be had only leaves the generic one
            pixbuf = None
        GLib.idle_add(self._deliver, key, pixbuf)

    def _skipped(self, key: tuple[str, int]) -> bool:
        """The pool passed over an icon of older lists: its callbacks go, unless the newest list asked for it since,
        which fetches it after all."""

        if key not in self._waiting:
            return False
        if self._asked[key] < self._draw:
            del self._waiting[key], self._asked[key]
        else:
            self._submit(key)
        return False

    def _deliver(self, key: tuple[str, int], pixbuf: GdkPixbuf.Pixbuf | None) -> bool:
        callbacks = self._waiting.pop(key, [])
        self._asked.pop(key, None)
        if pixbuf is None:
            return False
        texture = Gdk.Texture.new_for_pixbuf(pixbuf)
        if key in self._drawn and self._drawn[key] >= self._draw - 1:   # a tile of the newest two draws: kept
            self._textures[key] = texture
            while len(self._textures) > self._keep:
                self._drawn.pop(self._textures.popitem(last=False)[0], None)
        for on_ready in callbacks:
            on_ready(texture)
        return False
