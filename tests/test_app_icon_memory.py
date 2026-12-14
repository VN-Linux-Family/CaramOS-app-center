"""Catalog icons (ui/common.app_icon) in memory only while on screen, decoded at the size shown (owner 13/12: icons
live on disk; RAM holds what is on screen). A 128 px PNG drawn at 48 px used to be kept at 128 px from the moment its
row was built, folded group or hidden page alike: 24 MB for the catalog's 107 icons."""

from __future__ import annotations

import tempfile
import unittest
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

import display_lock  # noqa: F401 - one test run at a time on this X server (display_lock.py)
from test_search_view import CATALOG, NEEDS_DISPLAY, GtkCase, png_bytes, settle, wait_for


@NEEDS_DISPLAY
class AppIconMemoryTests(GtkCase):
    def setUp(self) -> None:
        super().setUp()
        from caramos_app_center.ui import common

        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        (Path(tmp.name) / "icons").mkdir()
        (Path(tmp.name) / "icons" / "big.png").write_bytes(png_bytes(128, 128))
        patcher = patch.object(common, "data_dir", lambda: Path(tmp.name))
        patcher.start()
        self.addCleanup(patcher.stop)
        self.common = common
        app = next(iter(CATALOG.apps.values()))
        self.app = replace(app, icon="big.png")
        self.assertEqual(Path(tmp.name) / "icons" / "big.png", self.app.icon_path(Path(tmp.name) / "icons"))

    def test_decoded_at_the_size_shown_only_while_on_screen(self) -> None:
        image = self.common.app_icon(self.app, 48)
        self.assertIsNone(image.get_paintable())   # built, not on screen: nothing read yet
        window = self.Gtk.Window()
        self.addCleanup(window.destroy)
        stack = self.Gtk.Stack()
        stack.add_named(image, "icon")
        stack.add_named(self.Gtk.Label(label="other"), "other")
        window.set_child(stack)
        window.present()
        wait_for(lambda: image.get_mapped())
        paintable = image.get_paintable()
        self.assertIsNotNone(paintable)
        self.assertEqual(48 * image.get_scale_factor(), paintable.get_intrinsic_width())
        stack.set_visible_child_name("other")   # another page: off screen
        wait_for(lambda: not image.get_mapped())
        settle(0.1)
        self.assertIsNone(image.get_paintable())
        stack.set_visible_child_name("icon")
        wait_for(lambda: image.get_paintable() is not None)
        self.assertEqual(48 * image.get_scale_factor(), image.get_paintable().get_intrinsic_width())


if __name__ == "__main__":
    unittest.main()
