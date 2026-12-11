"""The History page (ui/history.py) over the Cinnamon scan fixture with changes of its own. GTK tests skip without a
display; they run without a .mo file, so they assert the English msgids."""

from __future__ import annotations

import unittest
from dataclasses import replace
from datetime import date, datetime
from pathlib import Path

from caramos_app_center.catalog import data_dir, load_catalog
from caramos_app_center.history import Change, ChangeDay
from caramos_app_center.inventory import parse_scan_output
from test_search_view import NEEDS_DISPLAY, GtkCase

ROOT = Path(__file__).parents[1]
FIXTURE = ROOT / "tests/data/inventory/cinnamon/scan.json"
TODAY = datetime.now().replace(hour=16, minute=42, second=0, microsecond=0)


class FakeStore:
    def __init__(self, changes) -> None:
        inventory = parse_scan_output(FIXTURE.read_text(encoding="utf-8"))[0]
        self.inventory = replace(inventory, changes=changes)


@NEEDS_DISPLAY
class HistoryViewTests(GtkCase):
    def view(self, changes, installed=()):
        from caramos_app_center.ui.history import HistoryView

        self.opened, self.apps, self.packages = [], [], []
        catalog = load_catalog(ROOT / "usr/share/caramos-app-center/catalog.json", recipe_dir=None)
        return HistoryView(FakeStore(changes), catalog, installed=lambda: set(installed),
                           on_open_entry=lambda entry: self.opened.append(entry.id),
                           on_open_app=lambda app: self.apps.append(app.id),
                           on_install_package=lambda package, name: self.packages.append((package, name)))

    def rows(self, view) -> list:
        return [row for row in self.widgets(view, self.Adw.ActionRow)]

    def texts(self, view) -> list[tuple[str, str]]:
        return [(row.get_title(), row.get_subtitle() or "") for row in self.rows(view)]

    def again(self, row):
        found = [b for b in self.widgets(row, self.Gtk.Button) if b.get_label() == "Install again"]
        return found[0] if found else None

    def changes(self):
        return [ChangeDay(TODAY.date(), [
                    Change(TODAY, "remove", "VLC", catalog_id="vlc", package="vlc"),
                    Change(TODAY.replace(minute=30), "remove", "GParted", package="gparted", icon="gparted"),
                    Change(TODAY.replace(minute=10), "update", "Firefox", version="133.0", entry_id="catalog:firefox",
                           catalog_id="firefox", package="firefox")], 38),
                ChangeDay(date(2026, 1, 2), [Change(datetime(2026, 1, 2, 9, 5), "install", "Máy chủ web nginx",
                                                    entry_id="deb:nginx", package="nginx")], 0)]

    def test_each_change_says_what_and_when(self):
        view = self.view(self.changes())
        self.assertEqual([("VLC", "Removed at 16:42"), ("GParted", "Removed at 16:30"),
                          ("Firefox", "Updated to 133.0 at 16:10"), ("38 parts of the system updated", ""),
                          ("Máy chủ web nginx", "Installed at 09:05")], self.texts(view))
        labels = [label.get_label() for label in self.widgets(view, self.Gtk.Label)]
        self.assertIn("Today", labels)
        self.assertIn("What was installed, removed and updated on this computer in the last 90 days.", labels)

    def test_removed_apps_install_again_and_apps_still_here_open_their_page(self):
        view = self.view(self.changes())
        vlc, gparted, firefox, _system, nginx = self.rows(view)
        self.again(vlc).emit("clicked")
        self.again(gparted).emit("clicked")
        self.assertEqual(["vlc"], self.apps)   # the catalog app's page: its Install button and notes
        self.assertEqual([("gparted", "GParted")], self.packages)
        self.assertIsNone(self.again(firefox))
        self.assertTrue(firefox.get_activatable() and nginx.get_activatable())
        firefox.get_parent().emit("row-activated", firefox)
        self.assertEqual(["catalog:firefox"], self.opened)

    def test_install_again_once_for_an_app_removed_twice(self):
        days = [ChangeDay(TODAY.date(), [Change(TODAY, "remove", "GParted", package="gparted"),
                                         Change(TODAY.replace(minute=0), "install", "GParted", package="gparted"),
                                         Change(TODAY.replace(minute=0, hour=9), "remove", "GParted",
                                                package="gparted")], 0)]
        view = self.view(days)
        self.assertEqual([True, False, False], [self.again(row) is not None for row in self.rows(view)])
        view.filter.set_selected(2)   # Removed: still only the newest
        self.assertEqual([True, False], [self.again(row) is not None for row in self.rows(view)])

    def test_no_install_again_for_what_is_back(self):
        view = self.view(self.changes(), installed={"vlc"})
        self.assertIsNone(self.again(self.rows(view)[0]))

    def test_the_filter(self):
        view = self.view(self.changes())
        view.filter.set_selected(2)   # Removed
        self.assertEqual(["VLC", "GParted"], [title for title, _ in self.texts(view)])
        view.filter.set_selected(3)   # Updated: the parts of the system too
        self.assertEqual(["Firefox", "38 parts of the system updated"],
                         [title for title, _ in self.texts(view)])
        view.filter.set_selected(1)   # Installed
        self.assertEqual(["Máy chủ web nginx"], [title for title, _ in self.texts(view)])

    def test_nothing_yet(self):
        view = self.view([])
        self.assertEqual([("Nothing was installed, removed or updated yet", "")], self.texts(view))


if __name__ == "__main__":
    unittest.main()
