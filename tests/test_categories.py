"""The category icons, the categories that show, and the grid of Find apps (ui/categories.py). GTK tests skip without
a display. Tests run without a .mo file, so they assert the English msgids."""

from __future__ import annotations

import os
import unittest

from caramos_app_center.apps_api import SiteCategory

NEEDS_DISPLAY = unittest.skipUnless(os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY"), "needs a display")


class CategoryTests(unittest.TestCase):
    def test_category_icons_follow_the_slug(self) -> None:
        from caramos_app_center.ui.categories import category_icon

        self.assertEqual("applications-internet-symbolic", category_icon("network"))
        self.assertEqual("chat-symbolic", category_icon("communication"))
        self.assertEqual("preferences-other-symbolic", category_icon("games"))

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
