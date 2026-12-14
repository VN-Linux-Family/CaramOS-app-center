"""The category icons, the categories that show, and the grid of Find apps (ui/categories.py). GTK tests skip without
a display, and every test skips where GTK 4 is not installed. Tests run without a .mo file, so they assert the English
msgids."""

from __future__ import annotations

import os
import time
import unittest
from pathlib import Path

import display_lock  # noqa: F401 - one test run at a time on this X server (display_lock.py)
from caramos_app_center.apps_api import SiteCategory
from test_search_view import NEEDS_GTK

ADWAITA = Path("/usr/share/icons/Adwaita")
# The categories of the VNLF apps site.
SLUGS = {"network", "development", "graphics", "audiovideo", "office", "game", "system", "education", "security",
         "communication", "science", "utility"}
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


@NEEDS_GTK
class CategoryTests(unittest.TestCase):
    def test_category_icons_follow_the_slug(self) -> None:
        from caramos_app_center.ui.categories import category_icon

        self.assertEqual(("applications-internet-symbolic", "web-browser-symbolic"), category_icon("network"))
        self.assertEqual(("chat-symbolic", "chat-message-new-symbolic"), category_icon("communication"))
        self.assertEqual(("applications-other-symbolic", "preferences-other-symbolic"), category_icon("games"))

    @unittest.skipUnless(ADWAITA.is_dir(), "no Adwaita icon theme")
    def test_each_category_draws_an_icon_of_its_own_in_adwaita(self) -> None:
        """Each list ends with a name Adwaita 46 (Ubuntu noble) has, so any theme draws something, and the icons
        Adwaita draws differ."""

        from caramos_app_center.ui.categories import CATEGORY_ICONS, OTHER_ICON

        self.assertEqual(SLUGS, set(CATEGORY_ICONS))
        names = {path.name.split(".")[0] for path in ADWAITA.rglob("*-symbolic*") if path.is_file()}
        lists = [*CATEGORY_ICONS.values(), OTHER_ICON]
        self.assertEqual([], [icons[-1] for icons in lists if icons[-1] not in names])
        last = [icons[-1] for icons in lists]
        self.assertEqual(len(last), len(set(last)))
        drawn = [next(name for name in icons if name in names) for icons in lists]
        self.assertEqual(len(drawn), len(set(drawn)), drawn)

    def test_shown_categories_skip_the_empty_ones(self) -> None:
        from caramos_app_center.ui.categories import shown_categories

        three = [SiteCategory("a", "A", 3), SiteCategory("b", "B", 0), SiteCategory("c", "C", None)]
        self.assertEqual([three[0], three[2]], shown_categories(three))


@NEEDS_DISPLAY
class GridTests(unittest.TestCase):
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

    def buttons(self, grid) -> list:
        found = []
        child = grid.get_first_child()
        while child is not None:
            found.append(child.get_child())
            child = child.get_next_sibling()
        return found

    def test_the_grid_holds_one_button_per_shown_category(self) -> None:
        from caramos_app_center.ui.categories import CategoryGrid

        opened = []
        grid = CategoryGrid([SiteCategory("a", "Alpha", 3), SiteCategory("b", "Beta", 0), SiteCategory("c", "Gamma")],
                            opened.append)
        buttons = self.buttons(grid)
        self.assertEqual(2, len(buttons))
        self.assertTrue(all(isinstance(b, self.Gtk.Button) for b in buttons))
        names = []
        for button in buttons:
            child = button.get_child().get_first_child()
            while child is not None:
                if isinstance(child, self.Gtk.Label):
                    names.append(child.get_label())
                child = child.get_next_sibling()
        self.assertEqual(["Alpha", "Gamma"], names)
        self.assertEqual((2, 6), (grid.get_min_children_per_line(), grid.get_max_children_per_line()))
        buttons[1].emit("clicked")
        self.assertEqual(["c"], opened)

    def test_each_category_is_one_tab_stop_that_opens_it(self) -> None:
        from caramos_app_center.ui.categories import CategoryGrid

        opened: list[str] = []
        grid = CategoryGrid([SiteCategory(slug, slug.upper()) for slug in "abc"], opened.append)
        window = self.Gtk.Window()
        window.set_child(grid)
        self.addCleanup(window.destroy)
        window.present()   # only shown widgets take the focus
        window.set_focus(None)
        stops = []
        for _ in range(3):
            window.child_focus(self.Gtk.DirectionType.TAB_FORWARD)
            stops.append(window.get_focus())
        self.assertEqual(self.buttons(grid), stops)
        for stop in stops:
            stop.activate()   # Enter: a button clicks a moment later
        wait_for(lambda: len(opened) == 3)
        self.assertEqual(["a", "b", "c"], opened)
