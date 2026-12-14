"""Themed icons keep their picture held by the App Center (ui/common.IconPins), so GTK 4.14's icon cache never hands the
main thread a picture one of its icon-loading threads is dropping (SIGSEGV in gtk_icon_theme_lookup_icon, VM test of
1.4.0 on System parts, 13/12)."""

from __future__ import annotations

import unittest

import display_lock  # noqa: F401 - one test run at a time on this X server (display_lock.py)
from test_search_view import NEEDS_DISPLAY, GtkCase, settle, wait_for


@NEEDS_DISPLAY
class IconPinsTests(GtkCase):
    def setUp(self) -> None:
        # Not GtkCase.setUp: it changes os.environ, and setenv while one of GTK's icon-loading threads reads the
        # environment crashes glibc. These tests start such threads, so each one also waits for them to end.
        self.addCleanup(settle, 0.5)
        from gi.repository import Gdk

        from caramos_app_center.ui import common

        self.common = common
        self.theme = self.Gtk.IconTheme.get_for_display(Gdk.Display.get_default())
        if not self.theme.has_icon("application-x-executable"):
            self.skipTest("the icon theme has no application-x-executable")

    def show(self, *widgets):
        window = self.Gtk.Window()
        self.addCleanup(window.destroy)
        box = self.Gtk.Box()
        for widget in widgets:
            box.append(widget)
        window.set_child(box)
        window.present()
        wait_for(lambda: all(widget.get_mapped() for widget in widgets))
        settle(0.2)
        return window

    def test_the_held_picture_is_the_one_the_image_draws(self) -> None:
        pins = self.common.IconPins()
        images = []
        for _ in range(3):
            image = self.Gtk.Image(pixel_size=40)
            image.set_from_gicon(self.common.theme_icon("application-x-executable"))
            images.append(image)
        held = pins.pin(images[0], images[0].get_gicon())
        self.assertIsNotNone(held)
        settle(0.3)   # GTK's own loading of the picture lets go of it once done
        before = held.__grefcount__
        self.show(*images)
        # Each image that draws it holds the same picture: GTK found the held one in its cache.
        self.assertGreaterEqual(held.__grefcount__, before + 3)

    def test_the_helpers_hold_their_pictures(self) -> None:
        from caramos_app_center.ui import installed, startup

        self.common.ICON_PINS._pins.clear()
        self.common.themed_image("application-x-executable", size=24)
        startup._icon("caramos-no-such-icon", 32)   # falls back to application-x-executable at 32 px
        held = {(key[1][0], key[2]) for key in self.common.ICON_PINS._pins}
        self.assertIn(("application-x-executable", 24), held)
        self.assertIn(("application-x-executable", 32), held)
        self.assertTrue(callable(installed.set_entry_icon))

    def test_no_pixel_size_nothing_held(self) -> None:
        pins = self.common.IconPins()
        image = self.Gtk.Image.new_from_gicon(self.common.theme_icon("application-x-executable"))
        self.assertIsNone(pins.pin(image, image.get_gicon()))
        self.assertEqual(0, len(pins))

    def test_the_same_icon_is_held_once_and_the_oldest_go_past_the_limit(self) -> None:
        pins = self.common.IconPins(limit=3)
        icon = self.common.theme_icon("application-x-executable")
        for size in (16, 16, 24, 32, 48, 64):
            pins.pin(self.Gtk.Image(pixel_size=size), icon)
        self.assertEqual(3, len(pins))
        self.assertEqual([32, 48, 64], [key[2] for key in pins._pins])

    def test_a_new_icon_theme_lets_the_pictures_go(self) -> None:
        pins = self.common.IconPins()
        pins.pin(self.Gtk.Image(pixel_size=16), self.common.theme_icon("application-x-executable"))
        self.assertEqual(1, len(pins))
        self.theme.emit("changed")
        self.assertEqual(0, len(pins))


if __name__ == "__main__":
    unittest.main()
