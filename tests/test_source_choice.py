"""The "Where to install from" section of a catalog app's page and the "2 sources" hint of its search row (owner 14/12:
an app on several sources shows them all and lets the user choose). GTK tests skip without a display; they assert the
English msgids."""

from __future__ import annotations

import os
import tempfile
import unittest
from unittest.mock import patch

from caramos_app_center import sources as srcs
from caramos_app_center.aptview import AptView
from caramos_app_center.flathub import FlathubApp

from test_search_view import CATALOG, NEEDS_DISPLAY, FakeApi, GtkCase, settle, wait_for


def flathub_info(app_id: str, version: str, verified: bool = True, size: int = 60_000_000) -> FlathubApp:
    return FlathubApp(id=app_id, name=app_id, summary="", developer="", licence="", free=True, icon_url="",
                      homepage="", download_size=size, installed_size=size, runtime="", verified=verified,
                      end_of_life=False, version=version)


@NEEDS_DISPLAY
class SourceChoiceTests(GtkCase):
    def view(self, *, flathub=None, apt=None, **kwargs):
        from caramos_app_center import aptview
        from caramos_app_center.ui import search
        from caramos_app_center.ui.search import SearchView

        # What Flathub and apt say: from the test, never from the network or the computer's apt.
        for target, name, value in ((search, "fetch_app", flathub or (lambda app_id: None)),
                                    (aptview, "read_apt_views", apt or (lambda names: {}))):
            patcher = patch.object(target, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        debs = patch("caramos_app_center.detect.installed_debs", lambda packages, *a, **k: self.debs & set(packages))
        debs.start()
        self.addCleanup(debs.stop)
        self.api = FakeApi()
        self.addCleanup(self.api.pool.shutdown, wait=True)
        self.actions: list = []
        self.installed_ids: set[str] = set()
        self.flatpaks: set[str] = set()
        self.debs: set[str] = set()
        view = SearchView(CATALOG, self.api, installed=lambda: self.installed_ids,
                          installed_flatpaks=lambda: self.flatpaks,
                          on_catalog_action=lambda app, action: self.actions.append((app.id, action)),
                          on_flathub=lambda app, action: None,
                          on_source_action=lambda app, source, action, old: self.actions.append(
                              (app.id, source.key, action, old.key if old else None)), **kwargs)
        window = self.Gtk.Window()
        window.set_child(view)
        self.addCleanup(window.destroy)
        return view

    def rows(self, page) -> list:
        from caramos_app_center.ui.source_choice import SourceRow

        return self.widgets(page, SourceRow)

    def titles(self, page) -> list[str]:
        return [self.labels(row)[0] for row in self.rows(page)]

    def chosen(self, page) -> list[str]:
        return [row.source.key for row in self.rows(page) if row.check.get_active()]

    def page_buttons(self, page) -> list[str]:
        return [b for b in self.buttons(page) if b in ("Install", "Open", "Remove", "Switch to this source")]

    def test_every_source_is_listed_the_recommended_one_first_and_chosen(self) -> None:
        view = self.view()
        page = view.open_catalog_app(CATALOG.app("vscode"))
        self.assertIn("Where to install from", self.labels(page))
        self.assertEqual(["The developer's apt repository (recommended)", "Flathub"], self.titles(page))
        self.assertEqual([srcs.OWN], self.chosen(page))
        self.assertIn("The developer's own version, updates itself. About 955 MB.", self.labels(page))
        self.assertIn("Flathub, runs apart from the system.", self.labels(page))
        # The line under the summary would say one source: the rows say each.
        self.assertNotIn("Source: The developer's apt repository, about 955 MB.", self.labels(page))
        self.click(page, "Install")
        self.assertEqual([("vscode", srcs.OWN, "install", None)], self.actions)

    def test_install_takes_the_chosen_row(self) -> None:
        view = self.view()
        page = view.open_catalog_app(CATALOG.app("vscode"))
        self.rows(page)[1].activate()
        self.assertEqual([srcs.FLATHUB_KEY], self.chosen(page))
        self.click(page, "Install")
        self.assertEqual([("vscode", srcs.FLATHUB_KEY, "install", None)], self.actions)

    def test_an_app_with_one_source_has_no_choice(self) -> None:
        view = self.view()
        page = view.open_catalog_app(CATALOG.app("telegram"))
        self.assertEqual([], self.rows(page))
        self.assertNotIn("Where to install from", self.labels(page))
        self.assertIn("Install", self.buttons(page))

    def test_the_installed_source_is_said_and_chosen_with_open_and_remove(self) -> None:
        view = self.view(launcher_of=lambda app: "")
        self.flatpaks = {"com.google.Chrome"}
        page = view.open_catalog_app(CATALOG.app("google-chrome"))
        self.assertEqual([srcs.FLATHUB_KEY], self.chosen(page))
        flathub_row = self.rows(page)[1]
        self.assertEqual(srcs.FLATHUB_KEY, flathub_row.source.key)
        self.assertIn("Installed", self.labels(flathub_row))
        self.assertNotIn("Installed", self.labels(self.rows(page)[0]))
        self.click(page, "Remove")
        self.assertEqual([("google-chrome", srcs.FLATHUB_KEY, "remove", None)], self.actions)

    def test_another_row_of_an_installed_app_offers_the_switch(self) -> None:
        view = self.view()
        self.flatpaks = {"com.google.Chrome"}
        page = view.open_catalog_app(CATALOG.app("google-chrome"))
        self.rows(page)[0].activate()   # the developer's .deb
        self.assertEqual(["Switch to this source"], self.page_buttons(page))
        self.click(page, "Switch to this source")
        self.assertEqual([("google-chrome", srcs.OWN, "switch", srcs.FLATHUB_KEY)], self.actions)

    def test_after_the_switch_the_new_source_is_installed_and_chosen(self) -> None:
        view = self.view()
        self.flatpaks = {"com.google.Chrome"}
        page = view.open_catalog_app(CATALOG.app("google-chrome"))
        self.rows(page)[0].activate()
        self.installed_ids, self.flatpaks = {"google-chrome"}, set()
        view.refresh_installed()
        self.assertEqual([srcs.OWN], self.chosen(page))
        self.assertIn("Installed", self.labels(self.rows(page)[0]))
        self.assertEqual(["Remove"], self.page_buttons(page))

    def test_an_ubuntu_twin_installed(self) -> None:
        view = self.view()
        self.debs = {"gimp"}
        page = view.open_catalog_app(CATALOG.app("gimp"))
        self.assertEqual([srcs.UBUNTU_KEY], self.chosen(page))
        self.assertEqual(["Flathub (recommended)", "Ubuntu software archive"], self.titles(page))
        self.assertEqual(["Remove"], self.page_buttons(page))

    def test_the_facts_reorder_the_rows(self) -> None:
        # VLC if Flathub had a 4.0: Ubuntu's 3.0 is not the same major.minor, Flathub (verified) comes first and is
        # chosen.
        view = self.view(flathub=lambda app_id: flathub_info(app_id, "4.0.1"),
                         apt=lambda names: {"vlc": AptView("", "3.0.20-3build6", "distro", 1, False, "")})
        page = view.open_catalog_app(CATALOG.app("vlc"))
        wait_for(lambda: self.titles(page)[0].startswith("Flathub"))
        self.assertEqual(["Flathub (recommended)", "Ubuntu software archive"], self.titles(page))
        self.assertEqual([srcs.FLATHUB_KEY], self.chosen(page))
        self.assertIn("Flathub, verified by the developer, runs apart from the system. Version 4.0.1, about 60 MB.",
                      self.labels(page))
        self.assertIn("Ubuntu software archive, an older version. Version 3.0.20, about 80 MB.", self.labels(page))

    def test_inkscape_recommends_flathub_over_ubuntus_1_2(self) -> None:
        # Owner 14/12: Ubuntu's 1.2 has Flathub's major version (1) but not its major.minor (1.4).
        view = self.view(flathub=lambda app_id: flathub_info(app_id, "1.4.4", size=310_000_000),
                         apt=lambda names: {"inkscape": AptView("", "1.2.2-2ubuntu12", "distro", 1, False, "")})
        page = view.open_catalog_app(CATALOG.app("inkscape"))
        wait_for(lambda: any("Version 1.2.2" in text for text in self.labels(page)))
        self.assertEqual(["Flathub (recommended)", "Ubuntu software archive"], self.titles(page))
        self.assertEqual([srcs.OWN], self.chosen(page))
        self.assertIn("Ubuntu software archive, an older version. Version 1.2.2.", self.labels(page))
        self.click(page, "Install")
        self.assertEqual([("inkscape", srcs.OWN, "install", None)], self.actions)

    def test_vlc_keeps_ubuntu_with_flathubs_major_minor(self) -> None:
        view = self.view(flathub=lambda app_id: flathub_info(app_id, "3.0.24", verified=False),
                         apt=lambda names: {"vlc": AptView("", "3.0.20-3build6", "distro", 1, False, "")})
        page = view.open_catalog_app(CATALOG.app("vlc"))
        wait_for(lambda: any("Version 3.0.24" in text for text in self.labels(page)))
        self.assertEqual(["Ubuntu software archive (recommended)", "Flathub"], self.titles(page))
        self.assertEqual([srcs.OWN], self.chosen(page))

    def test_a_row_the_user_picked_stays_picked_when_the_facts_come(self) -> None:
        from threading import Event

        answer = Event()

        def slow(app_id):
            answer.wait(10)
            return flathub_info(app_id, "4.0.1")

        view = self.view(flathub=slow,
                         apt=lambda names: {"vlc": AptView("", "3.0.20-3build6", "distro", 1, False, "")})
        page = view.open_catalog_app(CATALOG.app("vlc"))
        self.rows(page)[0].activate()   # Ubuntu's, the first row before the facts
        answer.set()
        wait_for(lambda: self.titles(page)[0].startswith("Flathub"))
        self.assertEqual([srcs.OWN], self.chosen(page))

    def test_a_later_page_drops_the_facts_of_an_earlier_one(self) -> None:
        from threading import Event

        answer = Event()

        def slow(app_id):
            answer.wait(10)
            return flathub_info(app_id, "4.0.1")

        view = self.view(flathub=slow)
        first = view.open_catalog_app(CATALOG.app("vlc"))
        view.open_catalog_app(CATALOG.app("vscode"))
        answer.set()
        settle(0.5)
        self.assertEqual("Ubuntu software archive (recommended)", self.titles(first)[0])

    def test_the_search_row_says_how_many_sources(self) -> None:
        view = self.view()
        view.search("visual studio code")
        wait_for(lambda: "Available in App Center" in self.labels(view))
        tile = next(tile for tile in self.widgets(view, self.AppTile) if getattr(tile, "app", None) is not None
                    and tile.app.id == "vscode")
        self.assertIn("2 sources", self.labels(tile))   # in place of "Source: ...", which would not fit next to it
        self.assertNotIn("Source: The developer's apt repository", self.labels(tile))

    def test_a_search_row_is_installed_from_any_source(self) -> None:
        view = self.view()
        self.flatpaks = {"com.visualstudio.code"}
        view.search("visual studio code")
        wait_for(lambda: "Available in App Center" in self.labels(view))
        tile = next(tile for tile in self.widgets(view, self.AppTile) if getattr(tile, "app", None) is not None
                    and tile.app.id == "vscode")
        self.assertIn("Installed", self.labels(tile))
        self.assertNotIn("Install", self.buttons(tile))

    def test_a_job_on_another_source_shows_on_the_page(self) -> None:
        from caramos_app_center.ui.jobs import JobState

        view = self.view()
        page = view.open_catalog_app(CATALOG.app("google-chrome"))
        view.on_job_change(JobState("Installing", 40, "", (), 0, 1, app_ids=("com.google.Chrome",), action="install"))
        self.assertIn("Installing… 40%", self.labels(page))


@NEEDS_DISPLAY
class SourceWindowTests(GtkCase):
    """The window installs, removes and switches the sources (ui/window.py _source_action)."""

    @classmethod
    def setUpClass(cls) -> None:
        super().setUpClass()
        from gi.repository import Adw, Gio

        cls.application = Adw.Application(application_id=f"net.vietnamlinuxfamily.CaramOSAppCenterSources{os.getpid()}",
                                          flags=Gio.ApplicationFlags.NON_UNIQUE)
        cls.application.register(None)

    def setUp(self) -> None:
        super().setUp()
        from caramos_app_center.ui import search
        from caramos_app_center.ui import window as window_module
        from caramos_app_center.ui.inventory_store import InventoryStore

        home = tempfile.TemporaryDirectory()
        self.addCleanup(home.cleanup)
        self.api = FakeApi()
        self.addCleanup(self.api.pool.shutdown, wait=True)
        for patcher in (patch.dict(os.environ, {"HOME": home.name}),
                        patch.object(window_module.MainWindow, "_detect_installed", lambda self: None),
                        patch.object(window_module.MainWindow, "_online", lambda self: True),
                        patch.object(window_module.MainWindow, "_apps_api", lambda _window: self.api),
                        patch.object(window_module.MainWindow, "_count_help", lambda self: None),
                        patch.object(window_module, "installed_apps", lambda catalog: set()),
                        patch.object(window_module, "installed_flatpaks", lambda: set()),
                        patch.object(InventoryStore, "load", lambda store, *, ram=False, updates="local": None),
                        patch.object(search, "fetch_app", lambda app_id: None)):
            patcher.start()
            self.addCleanup(patcher.stop)
        self.window = window_module.MainWindow(self.application, CATALOG, first_run=False)
        self.addCleanup(self.window.destroy)
        self.jobs: list = []

        def start(apps, action, after, helper_action="", helper_args=None, groups=None, *, stay=False):
            self.jobs.append(([app.id for app in apps], action, helper_action, helper_args, groups, after))

        self.window._start_install = start

    def source(self, app_id: str, key: str) -> srcs.Source:
        return srcs.by_key(srcs.sources_of(CATALOG.app(app_id)), key)

    def test_the_flathub_source_installs_from_flathub(self) -> None:
        self.window._source_action(CATALOG.app("google-chrome"), self.source("google-chrome", srcs.FLATHUB_KEY),
                                   "install", None)
        self.assertEqual([(["com.google.Chrome"], "install", "flathub-install", None, None)],
                         [job[:5] for job in self.jobs])

    def test_the_ubuntu_source_installs_its_packages(self) -> None:
        self.window._source_action(CATALOG.app("obs-studio"), self.source("obs-studio", srcs.UBUNTU_KEY), "install",
                                   None)
        self.assertEqual([(["obs-studio"], "install", "pkg-install", ["obs-studio"], {"packages": ["obs-studio"]})],
                         [job[:5] for job in self.jobs])

    def test_the_own_source_goes_the_catalogs_way(self) -> None:
        calls: list = []
        with patch.object(self.window, "_store_action", lambda app, action: calls.append((app.id, action))):
            self.window._source_action(CATALOG.app("vscode"), self.source("vscode", srcs.OWN), "install", None)
        self.assertEqual([("vscode", "install")], calls)

    def test_a_switch_installs_first_then_removes_the_old_one(self) -> None:
        app = CATALOG.app("google-chrome")
        self.window._switch_source(app, self.source("google-chrome", srcs.FLATHUB_KEY),
                                   self.source("google-chrome", srcs.OWN))
        self.assertEqual([(["com.google.Chrome"], "install", "flathub-install")], [job[:3] for job in self.jobs])
        self.jobs[0][5]({"com.google.Chrome": (True, "")})
        self.assertEqual([(["google-chrome"], "remove", "")], [job[:3] for job in self.jobs[1:]])
        self.jobs[1][5]({"google-chrome": (True, "")})

    def test_a_failed_install_keeps_the_old_one(self) -> None:
        app = CATALOG.app("google-chrome")
        self.window._switch_source(app, self.source("google-chrome", srcs.OWN),
                                   self.source("google-chrome", srcs.FLATHUB_KEY))
        self.assertEqual(1, len(self.jobs))
        self.jobs[0][5]({"google-chrome": (False, "download failed")})
        self.assertEqual(1, len(self.jobs))   # no removal of the Flathub copy

    def test_a_cancelled_password_keeps_the_old_one(self) -> None:
        app = CATALOG.app("gimp")
        self.window._switch_source(app, self.source("gimp", srcs.UBUNTU_KEY), self.source("gimp", srcs.OWN))
        self.jobs[0][5](None)
        self.assertEqual(1, len(self.jobs))

    def test_the_picker_counts_an_app_installed_from_flathub(self) -> None:
        self.window.flatpaks = {"com.google.Chrome"}
        self.assertIn("google-chrome", self.window.installed_any())
        self.assertNotIn("google-chrome", self.window.installed)


if __name__ == "__main__":
    unittest.main()
