"""Page widths and the window's first size (ui/common.py, ui/window.py). GTK tests skip without a display, and the
size tests skip where GTK 4 is not installed."""

from __future__ import annotations

import unittest

from test_search_view import NEEDS_DISPLAY, NEEDS_GTK


@NEEDS_GTK
class DefaultWindowSizeTests(unittest.TestCase):
    def test_default_window_size_follows_the_monitor(self) -> None:
        from caramos_app_center.ui.common import default_window_size

        for monitor, window in (((1920, 1080), (1536, 918)), ((1366, 768), (1093, 704)),
                                ((1280, 800), (1080, 736)), ((3840, 2160), (1600, 1000)),
                                ((1024, 600), (976, 536))):
            with self.subTest(monitor=monitor):
                self.assertEqual(window, default_window_size(*monitor))

    def test_monitor_size_reads_the_first_monitor_of_a_list(self) -> None:
        from caramos_app_center.ui.common import monitor_size

        class Rect:
            width, height = 1920, 1080

        class Monitor:
            def get_geometry(self):
                return Rect()

        class Monitors:
            def __init__(self, items) -> None:
                self.items = items

            def get_item(self, index):
                return self.items[index] if index < len(self.items) else None

        self.assertEqual((1920, 1080), monitor_size(Monitors([Monitor()])))
        self.assertIsNone(monitor_size(Monitors([])))
        self.assertIsNone(monitor_size(None))


@NEEDS_DISPLAY
class WidgetTests(unittest.TestCase):
    def test_clamp_grows_past_720(self) -> None:
        from gi.repository import Gtk

        from caramos_app_center.ui.common import clamp

        for args, expected in (((), (1040, 720)), ((480,), (480, 480)), ((1240,), (1240, 720)),
                               ((560,), (560, 560))):
            with self.subTest(args=args):
                widget = clamp(Gtk.Box(), *args)
                self.assertEqual(expected, (widget.get_maximum_size(), widget.get_tightening_threshold()))
        self.assertEqual(300, clamp(Gtk.Box(), 1240, 300).get_tightening_threshold())

    def test_paragraph_keeps_lines_short(self) -> None:
        from gi.repository import Gtk

        from caramos_app_center.ui.common import paragraph

        text = Gtk.Label(label="x")
        self.assertIs(text, paragraph(text))
        self.assertEqual(80, text.get_max_width_chars())
        self.assertTrue(text.get_wrap())
        self.assertEqual(0.0, text.get_xalign())
        self.assertEqual(Gtk.Align.START, text.get_halign())


@NEEDS_DISPLAY
class ThemeIconTests(unittest.TestCase):
    """GTK looks for every name in a theme before the themes it inherits: an app's own icon that only hicolor has must
    not lose to a fallback the theme draws."""

    def test_the_first_name_the_theme_has_wins(self) -> None:
        import tempfile
        from pathlib import Path

        from gi.repository import Gdk, Gtk

        from caramos_app_center.ui.common import theme_icon

        folder = tempfile.mkdtemp()
        icon = Path(folder, "hicolor", "48x48", "apps", "caramos-test-own-icon.png")
        icon.parent.mkdir(parents=True)
        icon.write_bytes(Path("/usr/share/icons/hicolor/48x48/apps").glob("*.png").__next__().read_bytes()
                         if any(Path("/usr/share/icons/hicolor/48x48/apps").glob("*.png")) else b"")
        theme = Gtk.IconTheme.get_for_display(Gdk.Display.get_default())
        theme.add_search_path(folder)
        if not theme.has_icon("caramos-test-own-icon"):
            self.skipTest("no hicolor picture to copy")
        first = lambda *names: theme_icon(*names).get_names()[0]   # noqa: E731  (a themed icon adds -symbolic)
        self.assertEqual("caramos-test-own-icon", first("caramos-test-own-icon", "application-x-executable"))
        self.assertEqual("application-x-executable", first("caramos-test-no-such-icon", "application-x-executable"))
        self.assertEqual("application-x-executable", first("", "application-x-executable"))
