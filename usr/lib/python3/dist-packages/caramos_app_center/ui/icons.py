"""Icons of the apps site: fetched and decoded on a small pool of threads, at the size they are shown, and kept in
memory, so a list draws again without decoding anything."""

from __future__ import annotations

from collections import OrderedDict
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import gi

gi.require_version("Gdk", "4.0")
from gi.repository import Gdk, GdkPixbuf, GLib  # noqa: E402

from .common import picture_fits  # noqa: E402


class IconLoader:
    """load() is called in the main loop and so is every on_ready. The fetch and the decode run in the pool."""

    def __init__(self, fetch: Callable[[str], Path | None], *, workers: int = 6, keep: int = 500) -> None:
        """fetch: AppsApi.icon_file (it blocks: the download into the disk cache, or the cached file)."""

        self._fetch = fetch
        self._keep = keep
        self._pool = ThreadPoolExecutor(max_workers=workers, thread_name_prefix="icons")
        self._textures: OrderedDict[tuple[str, int], Gdk.Texture] = OrderedDict()
        self._waiting: dict[tuple[str, int], list[Callable[[Gdk.Texture], None]]] = {}

    def load(self, url: str, size: int, scale: int, on_ready: Callable[[Gdk.Texture], None]) -> None:
        """Give on_ready the texture of the icon at url, size * scale pixels on the longer side: at once when it is
        kept, later when it arrives. A missing, refused, broken or too big picture calls nothing."""

        pixels = max(1, size * scale)
        key = (url, pixels)
        texture = self._textures.get(key)
        if texture is not None:
            self._textures.move_to_end(key)
            on_ready(texture)
            return
        if key in self._waiting:
            self._waiting[key].append(on_ready)
            return
        self._waiting[key] = [on_ready]
        try:
            self._pool.submit(self._work, key)
        except RuntimeError:   # closed
            self._waiting.pop(key, None)

    def close(self) -> None:
        self._pool.shutdown(wait=False, cancel_futures=True)

    def _work(self, key: tuple[str, int]) -> None:
        url, pixels = key
        pixbuf = None
        try:
            path = self._fetch(url)
            if path is not None and picture_fits(str(path)):
                pixbuf = GdkPixbuf.Pixbuf.new_from_file_at_scale(str(path), pixels, pixels, True)
        except Exception:   # an icon that cannot be had only leaves the generic one
            pixbuf = None
        GLib.idle_add(self._deliver, key, pixbuf)

    def _deliver(self, key: tuple[str, int], pixbuf: GdkPixbuf.Pixbuf | None) -> bool:
        callbacks = self._waiting.pop(key, [])
        if pixbuf is None:
            return False
        texture = Gdk.Texture.new_for_pixbuf(pixbuf)
        self._textures[key] = texture
        while len(self._textures) > self._keep:
            self._textures.popitem(last=False)
        for on_ready in callbacks:
            on_ready(texture)
        return False
