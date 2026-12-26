"""Find apps: the search page and the site app's page (ui/search.py, ui/site_detail.py), with a fake apps API.
GTK tests skip without a display. Tests run without a .mo file, so they assert the English msgids."""

from __future__ import annotations

import os
import tempfile
import threading
import time
import unittest
import urllib.error
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

import display_lock  # noqa: F401 - one test run at a time on this X server (display_lock.py)
from caramos_app_center import app_logs, app_reports, apps_api
from caramos_app_center.apps_api import ApiError, SearchPage, SiteApp, SiteAppDetail, SiteCategory
from caramos_app_center.catalog import load_catalog

ROOT = Path(__file__).parents[1]
DIST = ROOT / "usr/lib/python3/dist-packages"
DATA = ROOT / "usr/share/caramos-app-center"
CATALOG = load_catalog(DATA / "catalog.json", DATA / "recipes")
NEEDS_DISPLAY = unittest.skipUnless(os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY"), "needs a display")


def _gtk_typelibs() -> bool:
    """Whether PyGObject finds GTK 4, libadwaita and GdkPixbuf, which every ui/ module needs in order to be imported.
    The GitHub runner has PyGObject without them."""

    try:
        import gi

        for namespace, version in (("Gtk", "4.0"), ("Adw", "1"), ("GdkPixbuf", "2.0")):
            gi.require_version(namespace, version)
    except (ImportError, ValueError):
        return False
    return True


# For tests that import ui/ but need no display: they skip where GTK 4 is not installed.
NEEDS_GTK = unittest.skipUnless(_gtk_typelibs(), "needs GTK 4 and libadwaita")


def site_app(slug: str, name: str, **kwargs) -> SiteApp:
    values = dict(slug=slug, name=name, short_desc=f"About {name}.", description="", icon_url="", flatpak_id="",
                  download_url="", website_url="", source_code_url="", license="", developer="", rating=None,
                  review_count=0, category_slug="graphics", category_name="Graphics", featured=False, verified=False)
    values.update(kwargs)
    return SiteApp(**values)


KRITA = site_app("org.kde.krita", "Krita", flatpak_id="org.kde.krita", developer="KDE", license="GPL-3.0",
                 website_url="https://krita.org", source_code_url="https://invent.kde.org/graphics/krita",
                 rating=4.6, review_count=12, icon_url="https://dl.flathub.org/icon.png")
ZED = site_app("zed", "Zed", flatpak_id="org.example.Zed")
FOTO = site_app("fotollection", "Fotollection", download_url="https://foto.example/download",
                website_url="https://foto.example")


class FakeApi:
    """Answers like AppsApi; a search for a query in `hold` waits until the test sets its event. `on_newer` keeps the
    callback each call was given, which a test fires from a pool thread as AppsApi does."""

    def __init__(self) -> None:
        self.apps = {"krita": [KRITA, FOTO]}
        self.hold: dict[str, threading.Event] = {}
        self.error: ApiError | None = None
        self.calls: list[tuple] = []
        self.pages = 1
        self.page2 = [site_app("second", "Second page app")]
        self.detail_hold: threading.Event | None = None
        self.shots: dict[str, bytes | None] = {}
        self.icons: dict[str, Path | None] = {}
        self.pool = ThreadPoolExecutor(max_workers=4)
        self.featured_list = [KRITA]
        self.home_list = [ZED]
        self.category_list = [SiteCategory("graphics", "Do hoa"), SiteCategory("office", "Van phong")]
        self.part_hold: dict[str, threading.Event] = {}     # "categories", "featured", "home"
        self.part_error: dict[str, ApiError] = {}
        self.on_newer: dict = {}

    def search(self, query, category="", page=1, *, on_newer=None):
        self.calls.append(("search", query, category, page))
        self.on_newer[("search", query, category, page)] = on_newer
        event = self.hold.get(query)
        if event is not None:
            event.wait(10)
        if self.error is not None:
            raise self.error
        apps = self.apps.get(query, [])
        if page > 1:
            apps = self.page2
        return SearchPage(apps, page, self.pages, len(apps))

    def _part(self, name, value, on_newer):
        self.on_newer[name] = on_newer
        event = self.part_hold.get(name)
        if event is not None:
            event.wait(10)
        if name in self.part_error:
            raise self.part_error[name]
        if self.error is not None:
            raise self.error
        return value

    def featured_only(self, *, on_newer=None):
        self.calls.append(("featured",))
        return self._part("featured", self.featured_list, on_newer)

    def home_picks(self, *, on_newer=None):
        self.calls.append(("home",))
        return self._part("home", self.home_list, on_newer)

    def categories(self, *, on_newer=None):
        self.calls.append(("categories",))
        return self._part("categories", self.category_list, on_newer)

    def newer(self, name, value) -> None:
        """What AppsApi does for a newer answer: the callback runs in a pool thread."""

        self.pool.submit(self.on_newer[name], value).result(10)

    def detail(self, slug, *, on_newer=None):
        self.calls.append(("detail", slug))
        self.on_newer[("detail", slug)] = on_newer
        if self.detail_hold is not None:
            self.detail_hold.wait(10)
        if self.error is not None:
            raise self.error
        app = {a.slug: a for a in (KRITA, FOTO)}[slug]
        return SiteAppDetail(app, ("https://dl.flathub.org/shot1.png",))

    def icon_file(self, url):
        return self.icons.get(url)

    def screenshot(self, url):
        return self.shots.get(url)


def wait_for(condition, seconds: float = 10.0) -> None:
    from gi.repository import GLib

    context = GLib.MainContext.default()
    deadline = time.monotonic() + seconds
    while not condition():
        if time.monotonic() > deadline:
            raise AssertionError("timed out")
        if not context.iteration(False):
            time.sleep(0.01)


def settle(seconds: float = 0.4) -> None:
    """Run the main loop for a while (what a debounce or a late answer needs)."""

    from gi.repository import GLib

    context = GLib.MainContext.default()
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if not context.iteration(False):
            time.sleep(0.01)


def png_bytes(width: int = 40, height: int = 30) -> bytes:
    from gi.repository import GdkPixbuf

    pixbuf = GdkPixbuf.Pixbuf.new(GdkPixbuf.Colorspace.RGB, True, 8, width, height)
    pixbuf.fill(0x2B6A44FF)
    return pixbuf.save_to_bufferv("png", [], [])[1]


TELEX = "caramos-test-telex"
_telex = None


def fake_telex():
    """An input method that types like Telex for one rule, "dd" gives "đ": it holds a "d" until the next key. It keeps
    the keys it was given, the widgets it was given as its client and its contexts that have one, and counts its resets.
    A text widget uses it with set_property("im-module", TELEX). The class is made and registered once, after GTK is
    loaded.

    In preedit mode (preedit_mode, which fake_lotus sets for one test) it types as Lotus does in CaramOS, which sets
    Lotus to Mode="Preedit": the letters of a word are the preedit, which the text widget draws at the cursor but which
    is not in its text, until a space or Enter commits the word. A reset drops the word, as GTK's own input method does
    (Fcitx5 commits it first). Each change of the preedit is announced (preedit-changed), and so is its end. A context's
    type(text) types the same way without key events."""

    global _telex
    if _telex is None:
        from gi.repository import Gdk, Gio, Gtk, Pango

        class FakeTelex(Gtk.IMContext):
            keys: list[str] = []
            clients: list = []
            contexts: list = []
            resets = 0
            preedit_mode = False
            held = ""
            word = ""
            client = None

            def do_set_client_widget(self, widget) -> None:
                FakeTelex.clients.append(widget)
                self.client = widget
                if widget is not None:
                    FakeTelex.contexts.append(self)

            def do_get_preedit_string(self):
                return self.word, Pango.AttrList(), len(self.word)

            def do_filter_keypress(self, event) -> bool:
                if event.get_event_type() != Gdk.EventType.KEY_PRESS:
                    return False
                keyval = event.get_keyval()
                if FakeTelex.preedit_mode and keyval in (Gdk.KEY_Return, Gdk.KEY_KP_Enter):
                    self.end_word("")
                    return False   # the box then takes Enter
                char = chr(Gdk.keyval_to_unicode(keyval) or 0)
                if not char.isprintable():
                    return False
                FakeTelex.keys.append(char)
                if FakeTelex.preedit_mode:
                    self.type(char)
                    return True
                if self.held == "d" and char == "d":
                    self.held = ""
                    self.emit("commit", "đ")
                    return True
                if self.held:
                    self.emit("commit", self.held)
                self.held = "d" if char == "d" else ""
                if not self.held:
                    self.emit("commit", char)
                return True

            def type(self, text: str) -> None:
                """Preedit mode: a letter joins the word held as the preedit, a space commits the word and itself."""

                for char in text:
                    if char == " ":
                        self.end_word(" ")
                        continue
                    if not self.word:
                        self.emit("preedit-start")
                    self.word += char
                    self.emit("preedit-changed")

            def end_word(self, after: str) -> None:
                word, self.word = self.word, ""
                if word:
                    self.emit("preedit-changed")
                    self.emit("preedit-end")
                if word + after:
                    self.emit("commit", word + after)

            def do_reset(self) -> None:
                FakeTelex.resets += 1
                self.held = ""
                if self.word:
                    self.word = ""
                    self.emit("preedit-changed")
                    self.emit("preedit-end")

        # Where no other input method module is installed, GTK would pick this one for every later text widget: the
        # one it picks now is pinned in the settings, unless they name one already.
        default = Gtk.IMMulticontext().get_context_id()
        Gio.IOExtensionPoint.implement("gtk-im-module", FakeTelex.__gtype__, TELEX, 0)
        settings = Gtk.Settings.get_default()
        if default and not settings.get_property("gtk-im-module"):
            settings.set_property("gtk-im-module", default)
        _telex = FakeTelex
    return _telex


def fake_lotus(test: unittest.TestCase):
    """The fake input method in preedit mode, for this test only."""

    telex = fake_telex()
    telex.preedit_mode = True
    test.addCleanup(setattr, telex, "preedit_mode", False)
    return telex


def typing_with_preedit(test: unittest.TestCase, entry):
    """Lotus in a search box: entry's text widget gets the fake input method in preedit mode, for this test only, and is
    realized, which gives the input method the widget, and focused, as the box a person types in. Returns the context
    the widget gives its keys to; its type(text) types a word as Lotus does."""

    telex = fake_lotus(test)
    text = entry.get_delegate()
    text.set_property("im-module", TELEX)
    text.realize()
    text.grab_focus_without_selecting()
    return next(context for context in reversed(telex.contexts) if context.client is text)


class GtkCase(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        import gi

        # CI's unit-test job has no GTK: a GtkCase without NEEDS_DISPLAY used to fail there ("Namespace Gtk not
        # available", 8/12 and 12/12) instead of skipping like the others.
        try:
            gi.require_version("Gtk", "4.0")
            gi.require_version("Adw", "1")
        except ValueError as error:
            raise unittest.SkipTest(str(error)) from error
        from gi.repository import Adw, Gtk

        if not Gtk.init_check():
            raise unittest.SkipTest("no display")
        Adw.init()
        from caramos_app_center.ui.categories import CategoryGrid
        from caramos_app_center.ui.tiles import AppTile, TileGrid

        cls.Adw, cls.Gtk, cls.CategoryGrid, cls.AppTile, cls.TileGrid = Adw, Gtk, CategoryGrid, AppTile, TileGrid

    def setUp(self) -> None:
        env = patch.dict(os.environ, {"LANGUAGE": "en_US:en", "PYTHONPATH": str(DIST)})
        env.start()
        self.addCleanup(env.stop)

    def widgets(self, widget, kind) -> list:
        found = [widget] if isinstance(widget, kind) else []
        child = widget.get_first_child()
        while child is not None:
            found += self.widgets(child, kind)
            child = child.get_next_sibling()
        return found

    def labels(self, widget) -> list[str]:
        return [label.get_label() for label in self.widgets(widget, self.Gtk.Label)]

    def buttons(self, widget) -> list[str]:
        return [button.get_label() for button in self.widgets(widget, self.Gtk.Button) if button.get_label()]

    def click(self, widget, label: str) -> None:
        for button in self.widgets(widget, self.Gtk.Button):
            if button.get_label() == label:
                button.emit("clicked")
                return
        raise AssertionError(f"no button {label!r} in {self.buttons(widget)}")


@NEEDS_DISPLAY
class SearchViewTests(GtkCase):
    def view(self, api=None, **kwargs):
        from caramos_app_center.ui import search
        from caramos_app_center.ui.search import SearchView

        # An app's page asks Flathub for the download size: never from the tests.
        flathub = patch.object(search, "fetch_app", lambda app_id: None)
        flathub.start()
        self.addCleanup(flathub.stop)
        self.api = api or FakeApi()
        self.addCleanup(self.api.pool.shutdown, wait=True)
        self.catalog_actions: list = []
        self.flathub_actions: list = []
        self.installed_ids: set[str] = set()
        self.flatpaks: set[str] = set()
        view = SearchView(CATALOG, self.api, installed=lambda: self.installed_ids,
                          installed_flatpaks=lambda: self.flatpaks,
                          on_catalog_action=lambda app, action: self.catalog_actions.append((app.id, action)),
                          on_flathub=lambda app, action: self.flathub_actions.append((app.slug, action)), **kwargs)
        window = self.Gtk.Window()
        window.set_child(view)
        self.addCleanup(window.destroy)
        return view

    def test_results_show_catalog_first(self) -> None:
        api = FakeApi()
        api.apps["zalo"] = [site_app("zalo-site", "Zalo (site)", flatpak_id="org.example.Zalo"), FOTO]
        view = self.view(api)
        view.search("zalo")
        wait_for(lambda: "On the VNLF apps site" in self.labels(view))
        titles = [text for text in self.labels(view) if text in ("Available in App Center", "On the VNLF apps site")]
        self.assertEqual(["Available in App Center", "On the VNLF apps site"], titles)
        tiles = [tile for tile in self.widgets(view, self.AppTile) if hasattr(tile, "app")]
        self.assertEqual("zalo-full", tiles[0].app.id)
        self.assertIn("Zalo (site)", self.labels(view))
        self.assertIn("Fotollection", self.labels(view))

    def test_site_app_the_catalog_has_is_not_shown_twice(self) -> None:
        api = FakeApi()
        api.apps["telegram"] = [site_app("tg", "Telegram duplicate", flatpak_id="org.telegram.desktop"), FOTO]
        view = self.view(api)
        view.search("telegram")
        wait_for(lambda: "Fotollection" in self.labels(view))
        self.assertNotIn("Telegram duplicate", self.labels(view))
        self.assertIn("Telegram", self.labels(view))   # the catalog's own row stays

    def test_site_result_with_a_catalog_alias_shows_only_the_catalog_row(self) -> None:
        api = FakeApi()
        # com.google.Chrome is the Flathub alias of the catalog's Google Chrome (installed from Google's package).
        api.apps["chrome"] = [site_app("chrome", "Chrome from the site", flatpak_id="com.google.Chrome"), FOTO]
        api.apps["browserx"] = [site_app("chrome", "Chrome from the site", flatpak_id="com.google.Chrome")]
        view = self.view(api)
        view.search("chrome")
        wait_for(lambda: "Fotollection" in self.labels(view))
        self.assertNotIn("Chrome from the site", self.labels(view))
        self.assertEqual(1, self.labels(view).count("Google Chrome"))
        self.click(view, "Install")   # the catalog row's button
        self.assertEqual([("google-chrome", "install")], self.catalog_actions[:1])
        self.assertEqual([], self.flathub_actions)
        # A query that only the site's text matches still shows the catalog app, once.
        view.search("browserx")
        wait_for(lambda: "Fotollection" not in self.labels(view))
        self.assertEqual(1, self.labels(view).count("Google Chrome"))
        self.assertNotIn("Chrome from the site", self.labels(view))
        self.assertNotIn("On the VNLF apps site", self.labels(view))

    def test_a_site_app_without_a_flathub_id_shows_as_the_catalog_app_of_its_slug(self) -> None:
        # The site's CHITUP Office has no Flathub id; its slug is the catalog's id. One row, the catalog's.
        chitup = site_app("chitup-office", "CHITUP OFFICE from the site", category_slug="office",
                          website_url="https://chitup.com/")
        api = FakeApi()
        api.apps["chitup"] = [chitup, FOTO]
        api.apps[""] = [chitup]
        view = self.view(api)
        view.search("chitup")
        wait_for(lambda: "Fotollection" in self.labels(view))
        self.assertNotIn("CHITUP OFFICE from the site", self.labels(view))
        self.assertEqual(1, self.labels(view).count("CHITUP Office"))
        self.click(view, "Install")   # the catalog row's button
        self.assertEqual([("chitup-office", "install")], self.catalog_actions)
        self.assertEqual([], self.flathub_actions)
        # In a category, where the catalog is not searched, the site's row is the catalog's too.
        view.open_category("office")
        wait_for(lambda: ("search", "", "office", 1) in self.api.calls and "Fotollection" not in self.labels(view))
        wait_for(lambda: "CHITUP Office" in self.labels(view))
        self.assertNotIn("CHITUP OFFICE from the site", self.labels(view))
        self.assertIn("Available in App Center", self.labels(view))
        # Installed or not comes from the catalog, the same way the merge drops it.
        self.assertFalse(view._site_installed(chitup))
        self.installed_ids.add("chitup-office")
        self.assertTrue(view._site_installed(chitup))
        self.assertFalse(view._site_installed(FOTO))
        self.assertEqual([FOTO], apps_api.merge_with_catalog([chitup, FOTO], CATALOG, "zzzz")[1])

    def test_older_response_is_ignored(self) -> None:
        api = FakeApi()
        api.apps["a"] = [site_app("old", "Old answer")]
        api.apps["ab"] = [site_app("new", "New answer")]
        api.hold["a"] = threading.Event()
        view = self.view(api)
        view.search("a")       # token 1: waits
        view.search("ab")      # token 2: answers first
        wait_for(lambda: "New answer" in self.labels(view))
        api.hold["a"].set()    # token 1 answers last
        wait_for(lambda: ("search", "a", "", 1) in api.calls)
        settle()
        self.assertIn("New answer", self.labels(view))
        self.assertNotIn("Old answer", self.labels(view))

    def test_offline_shows_status_page(self) -> None:
        api = FakeApi()
        api.error = ApiError("offline")
        view = self.view(api)
        view.search("krita")
        wait_for(lambda: "No Internet connection" in [p.get_title() for p in self.widgets(view, self.Adw.StatusPage)])
        titles = [page.get_title() for page in self.widgets(view, self.Adw.StatusPage)]
        self.assertIn("No Internet connection", titles)
        self.assertIn("Try again", self.buttons(view))
        # Try again asks again, and the site answers this time.
        api.error = None
        self.click(view, "Try again")
        wait_for(lambda: "Fotollection" in self.labels(view))

    class FakeMonitor:
        """What SearchView and the window ask of Gio.NetworkMonitor: connect(), and the test's own "network-changed"."""

        def __init__(self) -> None:
            self.handlers: list = []

        def connect(self, signal, handler) -> None:
            assert signal == "network-changed"
            self.handlers.append(handler)

        def change(self) -> None:
            for handler in list(self.handlers):
                handler(self, True)

    def test_the_network_coming_back_retries_once_while_the_offline_page_shows(self) -> None:
        api = FakeApi()
        api.error = ApiError("offline")
        monitor, online = self.FakeMonitor(), [False]
        view = self.view(api, monitor=monitor, online=lambda: online[0])
        view.search("krita")
        wait_for(lambda: "No Internet connection" in [p.get_title() for p in self.widgets(view, self.Adw.StatusPage)])
        self.assertEqual(1, len(monitor.handlers))   # one handler for the view
        asked = len(api.calls)
        monitor.change()                             # the monitor fires, still offline: nothing
        settle(0.1)
        self.assertEqual(asked, len(api.calls))
        api.error, online[0] = None, True
        monitor.change()
        wait_for(lambda: "Fotollection" in self.labels(view))
        retried = len(api.calls)
        self.assertGreater(retried, asked)
        monitor.change()                             # online again: no second retry, the page is gone
        settle(0.1)
        self.assertEqual(retried, len(api.calls))

    def test_each_offline_page_does_not_add_a_handler_and_a_visible_page_is_needed(self) -> None:
        api = FakeApi()
        api.error = ApiError("offline")
        monitor, online = self.FakeMonitor(), [True]
        view = self.view(api, monitor=monitor, online=lambda: online[0])
        view.search("krita")
        wait_for(lambda: "No Internet connection" in [p.get_title() for p in self.widgets(view, self.Adw.StatusPage)])
        self.click(view, "Try again")
        wait_for(lambda: "No Internet connection" in [p.get_title() for p in self.widgets(view, self.Adw.StatusPage)])
        self.assertEqual(1, len(monitor.handlers))
        api.error = ApiError("server")                # another kind of error is not the offline page
        self.click(view, "Try again")
        wait_for(lambda: "The apps site is not answering" in
                 [p.get_title() for p in self.widgets(view, self.Adw.StatusPage)])
        asked = len(api.calls)
        monitor.change()
        settle(0.1)
        self.assertEqual(asked, len(api.calls))

    def test_server_error_says_the_site_is_not_answering(self) -> None:
        api = FakeApi()
        api.error = ApiError("server")
        view = self.view(api)
        view.search("krita")
        wait_for(lambda: "The apps site is not answering" in
                 [page.get_title() for page in self.widgets(view, self.Adw.StatusPage)])

    def test_no_results_says_so(self) -> None:
        view = self.view()
        view.search("qqqq")
        wait_for(lambda: "Nothing found" in [p.get_title() for p in self.widgets(view, self.Adw.StatusPage)])
        self.assertNotIn("Ask for this app", self.buttons(view))   # the window did not offer to ask

    def test_no_results_offers_to_ask_for_the_app(self) -> None:
        # Owner 2026-12-11: a search that finds nothing has "Nhờ tìm app", with the words typed.
        asked = []
        view = self.view(on_ask=asked.append)
        view.search("qqqq")
        wait_for(lambda: "Nothing found" in [p.get_title() for p in self.widgets(view, self.Adw.StatusPage)])
        self.click(view, "Ask for this app")
        self.assertEqual(["qqqq"], asked)

    def test_results_end_with_asking_for_another_app(self) -> None:
        asked = []
        view = self.view(on_ask=asked.append)
        view.search("krita")
        wait_for(lambda: "Ask for an app" in self.buttons(view))
        self.assertIn("Not the app you need?", self.labels(view))
        self.click(view, "Ask for an app")
        self.assertEqual(["krita"], asked)

    def test_empty_query_shows_categories(self) -> None:
        view = self.view()
        wait_for(lambda: "Do hoa" in self.labels(view))
        self.assertIn("Van phong", self.labels(view))
        self.assertIn("Categories", self.labels(view))
        self.assertIn("Featured apps", self.labels(view))
        self.assertIn("Krita", self.labels(view))

    def status_titles(self, view) -> list[str]:
        return [page.get_title() for page in self.widgets(view, self.Adw.StatusPage)]

    def record_draws(self, view) -> list[bool]:
        """The keep_scroll argument of every draw from now on."""

        draws: list[bool] = []
        draw = view._draw

        def spy(keep_scroll=False) -> None:
            draws.append(keep_scroll)
            draw(keep_scroll=keep_scroll)

        view._draw = spy
        return draws

    def all_parts_known(self, view) -> None:
        parts = view._browse
        wait_for(lambda: parts.categories is not None and parts.featured is not None and parts.home is not None)

    def test_browse_draws_each_part_when_it_comes(self) -> None:
        api = FakeApi()
        api.part_hold["categories"] = threading.Event()
        self.addCleanup(api.part_hold["categories"].set)
        view = self.view(api)
        wait_for(lambda: "Krita" in self.labels(view))
        self.assertIn("Featured apps", self.labels(view))
        self.assertNotIn("Do hoa", self.labels(view))
        self.assertEqual([], self.widgets(view, self.CategoryGrid))
        api.part_hold["categories"].set()
        wait_for(lambda: "Do hoa" in self.labels(view))
        self.assertIn("Krita", self.labels(view))

    def test_the_picks_can_come_after_the_categories(self) -> None:
        api = FakeApi()
        api.part_hold["featured"] = threading.Event()
        self.addCleanup(api.part_hold["featured"].set)
        view = self.view(api)
        wait_for(lambda: "Do hoa" in self.labels(view))
        self.assertNotIn("Featured apps", self.labels(view))
        draws = self.record_draws(view)
        api.part_hold["featured"].set()
        wait_for(lambda: "Krita" in self.labels(view))
        self.assertEqual([True], draws)   # the second part redraws in place

    def test_a_failed_part_does_not_hide_the_other(self) -> None:
        api = FakeApi()
        api.part_error["categories"] = ApiError("server")
        view = self.view(api)
        wait_for(lambda: "Krita" in self.labels(view))
        settle(0.1)
        self.assertEqual([], self.status_titles(view))
        self.assertNotIn("Do hoa", self.labels(view))

        api = FakeApi()
        api.part_error["featured"] = ApiError("server")
        api.part_error["home"] = ApiError("server")
        view = self.view(api)
        wait_for(lambda: "Do hoa" in self.labels(view))
        settle(0.1)
        self.assertEqual([], self.status_titles(view))
        self.assertNotIn("Featured apps", self.labels(view))

    def test_both_parts_failing_shows_the_error_page(self) -> None:
        api = FakeApi()
        api.error = ApiError("server")
        view = self.view(api)
        wait_for(lambda: "The apps site is not answering" in self.status_titles(view))
        # An offline answer from either part makes it the "No Internet connection" page, so the network coming back retries.
        api = FakeApi()
        api.part_error["categories"] = ApiError("server")
        api.part_error["featured"] = ApiError("offline")
        api.part_error["home"] = ApiError("server")
        view = self.view(api)
        wait_for(lambda: "No Internet connection" in self.status_titles(view))

    def test_featured_wins_when_not_empty(self) -> None:
        api = FakeApi()
        api.part_hold["home"] = threading.Event()
        self.addCleanup(api.part_hold["home"].set)
        view = self.view(api)
        wait_for(lambda: "Krita" in self.labels(view) and "Do hoa" in self.labels(view))
        draws = self.record_draws(view)
        api.part_hold["home"].set()
        wait_for(lambda: view._browse.home is not None)
        settle(0.2)
        self.assertEqual([], draws)   # the late home answer changes nothing, so nothing is redrawn
        self.assertIn("Krita", self.labels(view))
        self.assertNotIn("Zed", self.labels(view))

    def test_home_picks_when_featured_is_empty(self) -> None:
        api = FakeApi()
        api.featured_list = []
        view = self.view(api)
        wait_for(lambda: "Zed" in self.labels(view))
        self.assertNotIn("Krita", self.labels(view))
        # featured failing is the same as featured empty
        api = FakeApi()
        api.part_error["featured"] = ApiError("offline")
        view = self.view(api)
        wait_for(lambda: "Zed" in self.labels(view))

    def test_the_home_picks_wait_for_featured_to_say_it_is_empty(self) -> None:
        api = FakeApi()
        api.featured_list = []
        api.part_hold["featured"] = threading.Event()
        self.addCleanup(api.part_hold["featured"].set)
        view = self.view(api)
        wait_for(lambda: "Do hoa" in self.labels(view))
        settle(0.2)
        self.assertNotIn("Zed", self.labels(view))   # home answered, featured has not: not known whose picks to show
        api.part_hold["featured"].set()
        wait_for(lambda: "Zed" in self.labels(view))

    def test_a_newer_answer_redraws_only_when_it_differs(self) -> None:
        view = self.view()
        wait_for(lambda: "Krita" in self.labels(view) and "Do hoa" in self.labels(view))
        self.all_parts_known(view)
        page = view.stack.get_child_by_name("page")
        settle(0.3)
        self.assertIs(page, view.stack.get_child_by_name("page"))   # the same answer calls nothing: nothing redrawn
        draws = self.record_draws(view)
        self.api.newer("featured", [ZED])
        wait_for(lambda: "Zed" in self.labels(view))
        self.assertNotIn("Krita", self.labels(view))
        self.assertEqual([True], draws)                 # the scroll position is kept
        self.assertIn("Do hoa", self.labels(view))

    def test_newer_home_picks_count_only_while_featured_is_empty(self) -> None:
        view = self.view()
        wait_for(lambda: "Krita" in self.labels(view))
        self.all_parts_known(view)
        draws = self.record_draws(view)
        self.api.newer("home", [FOTO])
        settle(0.2)
        self.assertEqual([], draws)
        self.assertNotIn("Fotollection", self.labels(view))
        api = FakeApi()
        api.featured_list = []
        view = self.view(api)
        wait_for(lambda: "Zed" in self.labels(view))
        api.newer("home", [FOTO])
        wait_for(lambda: "Fotollection" in self.labels(view))

    def test_a_newer_answer_before_the_first_one_is_ignored(self) -> None:
        api = FakeApi()
        for name in ("featured", "categories"):
            api.part_hold[name] = threading.Event()
            self.addCleanup(api.part_hold[name].set)
        view = self.view(api)
        wait_for(lambda: "featured" in api.on_newer and "categories" in api.on_newer)
        api.newer("featured", [ZED])
        api.newer("categories", [SiteCategory("education", "Giao duc")])
        settle(0.2)
        api.part_hold["featured"].set()
        api.part_hold["categories"].set()
        wait_for(lambda: "Krita" in self.labels(view) and "Do hoa" in self.labels(view))
        self.assertNotIn("Zed", self.labels(view))
        self.assertNotIn("Giao duc", self.labels(view))

    def test_newer_categories_update_the_dropdown_and_the_grid_keeping_the_chosen_one(self) -> None:
        view = self.view()
        wait_for(lambda: "Do hoa" in self.labels(view))
        dropdown = self.widgets(view, self.Gtk.DropDown)[0]
        dropdown.set_selected(2)   # "Van phong"
        wait_for(lambda: ("search", "", "office", 1) in self.api.calls)
        self.assertEqual("office", view.category)
        self.api.newer("categories", [SiteCategory("education", "Giao duc"), SiteCategory("graphics", "Do hoa"),
                                      SiteCategory("office", "Van phong")])
        names = lambda: [dropdown.get_model().get_string(i) for i in range(dropdown.get_model().get_n_items())]
        wait_for(lambda: "Giao duc" in names())
        self.assertEqual(["All categories", "Giao duc", "Do hoa", "Van phong"], names())
        self.assertEqual("Van phong", dropdown.get_selected_item().get_string())   # still the chosen one, by slug
        self.assertEqual("office", view.category)
        self.assertEqual(3, len(view.categories))
        self.assertEqual(1, sum(1 for call in self.api.calls if call[0] == "search"))   # nothing was asked again

    def test_a_refresh_for_an_old_query_is_ignored(self) -> None:
        api = FakeApi()
        api.apps["a"] = [KRITA]
        api.apps["ab"] = [ZED]
        view = self.view(api)
        view.search("a")
        wait_for(lambda: "Krita" in self.labels(view))
        view.search("ab")
        wait_for(lambda: "Zed" in self.labels(view))
        api.newer(("search", "a", "", 1), SearchPage([FOTO], 1, 1, 1))
        settle(0.3)
        self.assertIn("Zed", self.labels(view))
        self.assertNotIn("Fotollection", self.labels(view))

    def test_a_newer_page_1_redraws_the_results_but_not_after_page_2_was_loaded(self) -> None:
        api = FakeApi()
        api.pages = 2
        view = self.view(api)
        view.search("krita")
        wait_for(lambda: "Fotollection" in self.labels(view))
        draws = self.record_draws(view)
        api.newer(("search", "krita", "", 1), SearchPage([ZED], 1, 2, 1))
        wait_for(lambda: "Zed" in self.labels(view))
        self.assertEqual([True], draws)
        self.click(view, "See more")
        wait_for(lambda: "Second page app" in self.labels(view))
        api.newer(("search", "krita", "", 1), SearchPage([FOTO], 1, 2, 1))
        settle(0.3)
        self.assertIn("Second page app", self.labels(view))
        self.assertIn("Zed", self.labels(view))

    def test_find_apps_opens_from_the_cache_without_network(self) -> None:
        """The real AppsApi, three cached answers older than 1 h and a network that fails: the page opens, and the
        failing refresh says nothing."""

        import json
        from urllib.parse import urlsplit

        from caramos_app_center.apps_api import ApiCache, AppsApi

        data = ROOT / "tests/data/api"
        now = [1_000_000.0]
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        cache = ApiCache(Path(folder.name), clock=lambda: now[0])
        answers = {"/api/categories": (data / "categories.json").read_bytes(),
                   "/api/apps": (data / "featured.json").read_bytes(),
                   "/api/apps/homepage": (data / "homepage.json").read_bytes()}

        class Response:
            def __init__(self, body: bytes) -> None:
                self.body, self.headers = body, {}

            def __enter__(self):
                return self

            def __exit__(self, *_args) -> None:
                return None

            def read(self, limit=None) -> bytes:
                return self.body

        attempts: list[str] = []
        online = [True]

        def opener(request, timeout=None):
            attempts.append(request.full_url)
            if not online[0]:
                raise urllib.error.URLError("no network")
            return Response(answers[urlsplit(request.full_url).path])

        api = AppsApi(cache, lang="vi", opener=opener, version="test", index_url=None)   # the API's answers
        self.addCleanup(api.pool.shutdown, wait=True)
        api.categories(), api.featured_only(), api.home_picks()   # fill the cache
        self.assertEqual(3, len(attempts))
        now[0] += 2 * 3600                                          # older than 1 h, younger than 7 days
        online[0] = False
        home = json.loads(answers["/api/apps/homepage"])
        name = home["editors_picks"][0]["name"]
        attempts.clear()
        view = self.view(api)
        wait_for(lambda: name in self.labels(view) and self.widgets(view, self.CategoryGrid))
        wait_for(lambda: len(attempts) >= 3)                        # the refreshes ran and failed
        settle(0.2)
        self.assertEqual([], self.status_titles(view))

    def grid_buttons(self, view) -> list:
        grids = self.widgets(view, self.CategoryGrid)
        return self.widgets(grids[0], self.Gtk.Button) if grids else []

    def test_browse_shows_categories_as_a_grid_without_counts(self) -> None:
        api = FakeApi()
        view = self.view(api)
        wait_for(lambda: "Do hoa" in self.labels(view))
        self.assertEqual(1, len(self.widgets(view, self.CategoryGrid)))
        self.assertEqual(["Do hoa", "Van phong"], [self.labels(b)[0] for b in self.grid_buttons(view)])
        settle(0.2)
        self.assertFalse([text for text in self.labels(view) if text[:1].isdigit() and text.endswith(" apps")])
        self.assertFalse([call for call in api.calls if call[0] == "count"])

    def test_empty_categories_leave_the_grid_and_the_dropdown(self) -> None:
        api = FakeApi()
        api.category_list = [SiteCategory("graphics", "Do hoa", 0), SiteCategory("office", "Van phong", 3)]
        view = self.view(api)
        wait_for(lambda: "Van phong" in self.labels(view))
        self.assertEqual(["Van phong"], [self.labels(b)[0] for b in self.grid_buttons(view)])
        dropdown = self.widgets(view, self.Gtk.DropDown)[0]
        self.assertEqual(["All categories", "Van phong"],
                         [dropdown.get_model().get_string(i) for i in range(dropdown.get_model().get_n_items())])

    def test_choosing_in_the_dropdown_skips_the_hidden_categories(self) -> None:
        api = FakeApi()
        api.category_list = [SiteCategory("graphics", "Do hoa", 0), SiteCategory("office", "Van phong", 3)]
        view = self.view(api)
        wait_for(lambda: "Van phong" in self.labels(view))
        self.widgets(view, self.Gtk.DropDown)[0].set_selected(1)
        wait_for(lambda: ("search", "", "office", 1) in api.calls)
        self.assertNotIn(("search", "", "graphics", 1), api.calls)

    def test_categories_without_a_count_all_show(self) -> None:
        view = self.view()
        wait_for(lambda: "Do hoa" in self.labels(view))
        self.assertEqual(["Do hoa", "Van phong"], [self.labels(b)[0] for b in self.grid_buttons(view)])

    def test_choosing_a_category_searches_it(self) -> None:
        api = FakeApi()
        api.apps[""] = [FOTO]
        view = self.view(api)
        wait_for(lambda: "Do hoa" in self.labels(view))
        view.open_category("graphics")
        wait_for(lambda: "Fotollection" in self.labels(view))
        self.assertIn(("search", "", "graphics", 1), api.calls)
        # The catalog's own apps are not mixed into a category of the site.
        self.assertNotIn("Available in App Center", self.labels(view))

    def test_the_ubuntu_archive_list_is_read_for_the_first_search_only(self) -> None:
        """Owner 13/12: nothing is loaded ahead of time. The start page needs no archive apps; the first search does,
        and later searches reuse what it read."""

        reads: list[int] = []
        api = FakeApi()
        view = self.view(api, load_apt_apps=lambda: reads.append(1) or [])
        wait_for(lambda: "Do hoa" in self.labels(view))
        settle()
        self.assertEqual([], reads)
        view.search("krita")
        wait_for(lambda: reads == [1])
        view.search("zed")
        settle()
        self.assertEqual([1], reads)

    def test_an_archive_apps_page_reads_its_description_when_it_opens(self) -> None:
        """The archive's list kept for searching has no descriptions (apt_apps.details): the page reads its own."""

        from caramos_app_center import apt_apps
        from test_apt_apps import GPARTED, write_part

        with tempfile.TemporaryDirectory() as tmp:
            lists, cache = Path(tmp) / "lists", Path(tmp) / "cache"
            lists.mkdir()
            write_part(lists, "noble_universe", GPARTED)
            view = self.view(FakeApi(), load_apt_apps=lambda: apt_apps.load(cache, [lists], lang="vi"))
            view.search("gparted")

            def archive_site():
                return next((tile.site for tile, _id, _installed in view._tiles
                             if getattr(tile, "site", None) is not None and tile.site.apt_package == "gparted"), None)

            wait_for(archive_site)
            self.assertEqual("", archive_site().description)
            view.open_app(archive_site())
            wait_for(lambda: any("GParted is a free partition manager." in text for text in self.labels(view)))

    def test_built_unseen_it_asks_the_site_only_once_shown(self) -> None:
        """Built behind the picker (its search box gets ready for the input method), Find apps asks the site for its
        start page and loads its icons only when it is on screen."""

        api = FakeApi()
        view = self.view(api, wait_until_shown=True)
        settle()
        self.assertEqual([], api.calls)
        view.get_root().present()
        wait_for(lambda: "Do hoa" in self.labels(view))
        self.assertIn(("featured",), api.calls)

    def test_open_category_before_the_first_look_does_not_load_the_start_page(self) -> None:
        api = FakeApi()
        api.apps[""] = [FOTO]
        view = self.view(api)
        view.open_category("graphics")
        wait_for(lambda: "Fotollection" in self.labels(view))
        settle()
        self.assertNotIn(("featured",), api.calls)
        selected = self.widgets(view, self.Gtk.DropDown)[0].get_selected_item()
        self.assertEqual("Do hoa", selected.get_string())

    def test_typing_asks_once_after_300_ms(self) -> None:
        api = FakeApi()
        view = self.view(api)
        wait_for(lambda: "Do hoa" in self.labels(view))
        entry = self.widgets(view, self.Gtk.SearchEntry)[0]
        for text in ("k", "kr", "kri"):
            entry.set_text(text)
        settle(0.1)
        self.assertEqual([], [call for call in api.calls if call[0] == "search"])
        wait_for(lambda: any(call[0] == "search" for call in api.calls))
        settle()
        self.assertEqual([("search", "kri", "", 1)], [call for call in api.calls if call[0] == "search"])

    def test_start_search_searches_every_category(self) -> None:
        api = FakeApi()
        view = self.view(api)
        wait_for(lambda: "Do hoa" in self.labels(view))
        view.open_category("graphics")
        wait_for(lambda: ("search", "", "graphics", 1) in api.calls)
        view.start_search("vs")
        wait_for(lambda: api.calls[-1] == ("search", "vs", "", 1))
        self.assertEqual("vs", self.widgets(view, self.Gtk.SearchEntry)[0].get_text())
        self.assertEqual(0, self.widgets(view, self.Gtk.DropDown)[0].get_selected())
        settle()
        # Only the debounced search for "vs": the dropdown going back to all categories asks nothing of its own.
        self.assertEqual([("search", "", "graphics", 1), ("search", "vs", "", 1)],
                         [call for call in api.calls if call[0] == "search"])

    def test_start_search_puts_the_cursor_after_the_text_at_once(self) -> None:
        """Before the main loop runs again: a key already on its way goes in after the text, not before it."""

        view = self.view()
        view.start_search("z")
        self.assertEqual(1, view.entry.get_position())
        view.entry.insert_text("a", view.entry.get_position())
        self.assertEqual("za", view.entry.get_text())
        wait_for(lambda: ("search", "za", "", 1) in self.api.calls)   # one search for both

    def test_asking_for_the_focus_again_leaves_a_focused_box_alone(self) -> None:
        """The second ask for the focus, from the main loop, finds the box focused: the person may be in the middle of a
        word or of a Telex syllable, so the cursor stays where it is and the input method is not reset."""

        telex = fake_telex()
        view = self.view()
        text = view.entry.get_delegate()
        text.set_property("im-module", TELEX)
        view.entry.set_text("kria")
        view.entry.set_position(2)
        text.grab_focus_without_selecting()
        self.assertTrue(text.is_focus())
        resets = telex.resets
        view._grab_again()
        self.assertEqual(2, view.entry.get_position())
        self.assertEqual(resets, telex.resets)

    def searches(self, api=None) -> list[tuple]:
        return [call for call in (api or self.api).calls if call[0] == "search"]

    def test_find_apps_searches_the_word_the_input_method_still_holds(self) -> None:
        """Lotus holds the word being typed as the preedit: the box shows it, but its text has it only once a space or
        Enter commits it. Find apps searches it after the same wait as a change of the text, without writing it into
        the box, which would put it in as text, and without resetting the input method in the middle of the word."""

        telex = fake_telex()
        view = self.view()
        wait_for(lambda: "Do hoa" in self.labels(view))   # the start page
        lotus = typing_with_preedit(self, view.entry)
        resets = telex.resets
        lotus.type("zalo")
        wait_for(lambda: "Available in App Center" in self.labels(view))
        self.assertEqual([("search", "zalo", "", 1)], self.searches())
        self.assertEqual(("", "zalo"), (view.entry.get_text(), view.query))
        self.assertEqual(resets, telex.resets)

    def test_committing_the_word_asks_nothing_more(self) -> None:
        """When the input method commits the word (a space here), the text has it and the preedit is empty: the words
        are the same, so nothing is asked again or drawn again, whether their answer is on its way or shown."""

        for when in ("on its way", "shown"):
            with self.subTest(when):
                api = FakeApi()
                hold = api.hold["zalo"] = threading.Event()
                view = self.view(api)
                self.addCleanup(hold.set)
                wait_for(lambda: "Do hoa" in self.labels(view))
                lotus = typing_with_preedit(self, view.entry)
                lotus.type("zalo")
                wait_for(lambda: ("search", "zalo", "", 1) in api.calls)
                if when == "shown":
                    hold.set()
                    wait_for(lambda: "Available in App Center" in self.labels(view))
                draws = self.record_draws(view)
                lotus.type(" ")
                self.assertEqual(("zalo ", ""), (view.entry.get_text(), lotus.word))
                wait_for(lambda: not view._timer)   # the wait after the commit is over
                hold.set()
                wait_for(lambda: "Available in App Center" in self.labels(view))
                settle()
                self.assertEqual([("search", "zalo", "", 1)], self.searches(api))
                self.assertEqual([] if when == "shown" else [False], draws)

    def test_a_space_typed_after_the_words_asks_nothing_more(self) -> None:
        """The same without an input method: a space after the words leaves them the same."""

        view = self.view()
        wait_for(lambda: "Do hoa" in self.labels(view))
        view.entry.set_text("krita")
        wait_for(lambda: "Fotollection" in self.labels(view))
        draws = self.record_draws(view)
        view.entry.set_text("krita ")
        wait_for(lambda: not view._timer)
        settle()
        self.assertEqual([("search", "krita", "", 1)], self.searches())
        self.assertEqual([], draws)

    def test_the_same_words_typed_after_an_error_ask_again(self) -> None:
        """Only words whose answer is on its way or shown are not asked again: after the error page they are."""

        api = FakeApi()
        view = self.view(api)
        wait_for(lambda: "Do hoa" in self.labels(view))
        api.error = ApiError("server")
        view.entry.set_text("krita")
        wait_for(lambda: "The apps site is not answering" in self.status_titles(view))
        api.error = None
        view.entry.set_text("krita ")
        wait_for(lambda: "Fotollection" in self.labels(view))
        self.assertEqual([("search", "krita", "", 1)] * 2, self.searches())

    def test_the_word_held_is_searched_where_the_cursor_is(self) -> None:
        """The box shows the word at the cursor, so it is searched there: "toán" with the cursor before it and "kế"
        typed is "kếtoán", and the space that commits "kế " makes it "kế toán"."""

        view = self.view()
        lotus = typing_with_preedit(self, view.entry)
        view.entry.set_text("toán")
        wait_for(lambda: ("search", "toán", "", 1) in self.api.calls)
        view.entry.set_position(0)
        lotus.type("kế")
        wait_for(lambda: ("search", "kếtoán", "", 1) in self.api.calls)
        self.assertEqual(("toán", 0), (view.entry.get_text(), view.entry.get_position()))
        lotus.type(" ")
        wait_for(lambda: ("search", "kế toán", "", 1) in self.api.calls)
        self.assertEqual(("kế toán", 3), (view.entry.get_text(), view.entry.get_position()))

    def test_a_box_emptied_for_a_key_typed_on_the_picker_keeps_no_old_word(self) -> None:
        """start_typing (for a key typed on the picker) empties the box and puts the cursor at its end, which resets the
        input method: it drops the word it held and says so. The search after it is the empty one, not the old word,
        and a word typed then is searched alone."""

        view = self.view()
        wait_for(lambda: "Do hoa" in self.labels(view))
        lotus = typing_with_preedit(self, view.entry)
        lotus.type("zalo")
        wait_for(lambda: ("search", "zalo", "", 1) in self.api.calls)
        view.start_typing()
        self.assertEqual("", lotus.word)
        wait_for(lambda: not view._timer)
        self.assertEqual(("", ""), (view.entry.get_text(), view.query))
        lotus.type("vlc")
        wait_for(lambda: ("search", "vlc", "", 1) in self.api.calls)
        self.assertEqual([("search", "zalo", "", 1), ("search", "vlc", "", 1)], self.searches())

    def test_after_the_clear_icon_the_box_still_shows_the_word_being_typed_and_searches_it(self) -> None:
        """GTK's clear icon (there while the box has text) empties the text and leaves the input method alone: the box
        still shows the word being typed, and Lotus goes on with it at the next key. Find apps searches what the box
        shows."""

        view = self.view()
        lotus = typing_with_preedit(self, view.entry)
        lotus.type("văn phòng")   # "văn " committed, "phòng" held
        wait_for(lambda: ("search", "văn phòng", "", 1) in self.api.calls)
        self.assertNotIn(("search", "văn", "", 1), self.api.calls)   # one wait for the text and the word held
        view.entry.set_text("")   # what the clear icon does: gtk_search_entry_icon_release
        wait_for(lambda: ("search", "phòng", "", 1) in self.api.calls)
        self.assertEqual(("", "phòng"), (view.entry.get_text(), lotus.word))

    def test_enter_searches_the_word_held_at_once_and_once(self) -> None:
        """Enter searches what the box shows at once, the word held included, without writing it into the box; Enter
        again, with the same words, asks nothing more."""

        view = self.view()
        wait_for(lambda: "Do hoa" in self.labels(view))
        lotus = typing_with_preedit(self, view.entry)
        lotus.type("zalo")
        view.entry.emit("activate")   # what Enter does
        self.assertEqual(("", "zalo", 0), (view.entry.get_text(), view.query, view._timer))
        wait_for(lambda: "Available in App Center" in self.labels(view))
        draws = self.record_draws(view)
        view.entry.emit("activate")
        settle()
        self.assertEqual([("search", "zalo", "", 1)], self.searches())
        self.assertEqual([], draws)

    def test_focus_search_keeps_the_text(self) -> None:
        view = self.view()
        view.entry.set_text("kri")
        view.focus_search()
        settle(0.1)
        self.assertEqual("kri", view.entry.get_text())

    def test_typing_on_find_apps_goes_to_the_search_box(self) -> None:
        view = self.view()
        self.assertIs(view.root_page.get_child(), view.entry.get_key_capture_widget())

    def test_clearing_the_entry_shows_the_start_page_again(self) -> None:
        view = self.view()
        view.search("krita")
        wait_for(lambda: "Fotollection" in self.labels(view))
        view.search("")
        wait_for(lambda: "Categories" in self.labels(view))

    def test_see_more_adds_the_next_page(self) -> None:
        api = FakeApi()
        api.pages = 2
        view = self.view(api)
        view.search("krita")
        wait_for(lambda: "See more" in self.buttons(view))
        self.click(view, "See more")
        wait_for(lambda: ("search", "krita", "", 2) in api.calls)
        settle()
        self.assertIn("Second page app", self.labels(view))
        self.assertIn("Krita", self.labels(view))

    def test_see_more_shows_a_catalog_app_once_too(self) -> None:
        api = FakeApi()
        api.pages = 2
        # Page 1 has the site's Chrome (alias of the catalog's); page 2 has the site's Telegram and Chrome again.
        api.apps["chrome"] = [FOTO]
        api.page2 = [site_app("tg", "Telegram from the site", flatpak_id="org.telegram.desktop"),
                     site_app("chrome", "Chrome from the site", flatpak_id="com.google.Chrome"),
                     site_app("other", "Other page 2 app")]
        view = self.view(api)
        view.search("chrome")
        wait_for(lambda: "See more" in self.buttons(view))
        self.assertEqual(1, self.labels(view).count("Google Chrome"))
        self.click(view, "See more")
        wait_for(lambda: "Other page 2 app" in self.labels(view))
        self.assertNotIn("Telegram from the site", self.labels(view))
        self.assertNotIn("Chrome from the site", self.labels(view))
        self.assertEqual(1, self.labels(view).count("Google Chrome"))   # already shown on page 1: not again
        self.assertEqual(1, self.labels(view).count("Telegram"))        # new catalog app from page 2: once

    def test_find_apps_uses_the_width(self) -> None:
        view = self.view()
        view.search("krita")
        wait_for(lambda: "Fotollection" in self.labels(view))
        clamps = self.widgets(view, self.Adw.Clamp)
        self.assertIn(1240, [clamp.get_maximum_size() for clamp in clamps])

    def test_home_picks_and_results_are_tiles(self) -> None:
        api = FakeApi()
        api.apps["zalo"] = [site_app("zalo-site", "Zalo (site)", flatpak_id="org.example.Zalo"), FOTO]
        view = self.view(api)
        wait_for(lambda: "Featured apps" in self.labels(view))
        grids = self.widgets(view, self.TileGrid)
        self.assertEqual(1, len(grids))
        self.assertEqual(["Krita"], [t.site.name for t in self.widgets(grids[0], self.AppTile)])
        self.assertEqual([], self.widgets(view, self.Gtk.ListBox))
        view.search("zalo")
        wait_for(lambda: "On the VNLF apps site" in self.labels(view))
        tiles = self.widgets(view, self.AppTile)
        self.assertEqual(2, len(self.widgets(view, self.TileGrid)))
        self.assertEqual("zalo-full", tiles[0].app.id)
        self.assertEqual(["Zalo (site)", "Fotollection"], [t.site.name for t in tiles if hasattr(t, "site")])
        self.assertEqual([], self.widgets(view, self.Gtk.ListBox))

    def test_activating_a_tile_opens_its_page(self) -> None:
        view = self.view()
        view.search("krita")
        wait_for(lambda: "Fotollection" in self.labels(view))
        tile = next(t for t in self.widgets(view, self.AppTile) if t.site is KRITA)
        tile.emit("activate")
        wait_for(lambda: "Rated 4.6 out of 5 from 12 reviews." in self.labels(view))

    def test_coming_back_to_find_apps_keeps_the_tiles(self) -> None:
        view = self.view()
        view.search("krita")
        wait_for(lambda: "Fotollection" in self.labels(view))
        before = self.widgets(view, self.AppTile)
        scroller = view.stack.get_child_by_name("page")
        self.assertIn("Install", self.buttons(before[0]))
        self.flatpaks = {"org.kde.krita"}
        view.refresh_installed()
        after = self.widgets(view, self.AppTile)
        self.assertEqual(before, after)   # the same tile objects
        self.assertIs(scroller, view.stack.get_child_by_name("page"))
        krita = next(t for t in after if t.site is KRITA)
        self.assertIn("Installed", self.labels(krita))
        self.assertNotIn("Install", self.buttons(krita))

    def test_a_site_tile_without_a_flatpak_keeps_its_download_page_when_the_catalog_app_is_installed(self) -> None:
        # The page never draws such an app as a site tile (the catalog app takes its place), so build the tile the
        # way the page does, through _site_grid, and let the in-place update reach it.
        chitup = site_app("chitup-office", "CHITUP OFFICE", website_url="https://chitup.com/")
        view = self.view()
        self.installed_ids.add("chitup-office")
        grid = view._site_grid([chitup])
        self.assertTrue(view._site_installed(chitup))
        tile = self.widgets(grid, self.AppTile)[0]
        self.assertEqual(["Open the download page"], self.buttons(tile))
        view.on_job_change(self.job("other", 10))
        self.assertEqual(["Open the download page"], self.buttons(tile))
        view.refresh_installed()
        self.assertEqual(["Open the download page"], self.buttons(tile))
        self.assertNotIn("Installed", self.labels(tile))

    def test_a_job_changes_tiles_in_place(self) -> None:
        from caramos_app_center.ui.search import job_app_id

        view = self.view()
        view.search("krita")
        wait_for(lambda: "Fotollection" in self.labels(view))
        before = self.widgets(view, self.AppTile)
        view.on_job_change(self.job(job_app_id(CATALOG, KRITA), 40))
        self.assertEqual(before, self.widgets(view, self.AppTile))
        self.assertIn("Installing… 40%", self.labels(view))
        view.on_job_change(self.job(job_app_id(CATALOG, KRITA), 70))
        self.assertIn("Installing… 70%", self.labels(view))
        view.on_job_change(None)
        self.assertIn("Installing… 70%", self.labels(view))   # kept until the installed state is read
        view.refresh_installed()
        self.assertEqual(before, self.widgets(view, self.AppTile))
        self.assertFalse([t for t in self.labels(view) if t.startswith("Installing")])
        self.assertIn("Install", self.buttons(view))

    def test_tile_buttons(self) -> None:
        view = self.view()
        view.search("krita")
        wait_for(lambda: "Fotollection" in self.labels(view))
        self.assertIn("Open the download page", self.buttons(view))
        self.click(view, "Install")
        self.assertEqual([("org.kde.krita", "install")], self.flathub_actions)

    def test_installed_flatpak_says_installed(self) -> None:
        view = self.view()
        self.flatpaks = {"org.kde.krita"}
        view.search("krita")
        wait_for(lambda: "Fotollection" in self.labels(view))
        self.assertIn("Installed", self.labels(view))
        self.assertNotIn("Install", self.buttons(view))

    def test_an_app_installed_from_its_package_says_installed(self) -> None:
        """Flameshot's package ships org.flameshot.Flameshot.desktop: no second copy from Flathub."""

        from caramos_app_center.ui import search

        class Info:
            def __init__(self, desktop_id):
                self.desktop_id = desktop_id

            def get_id(self):
                return self.desktop_id

        view = self.view()
        with patch.object(search.Gio.AppInfo, "get_all", lambda: [Info("org.kde.krita.desktop")]):
            view.search("krita")
            wait_for(lambda: "Fotollection" in self.labels(view))
            self.assertIn("Installed", self.labels(view))
            self.assertNotIn("Install", self.buttons(view))
            site = site_app("krita", "Krita", flatpak_id="org.kde.krita")
            self.assertTrue(view.installed_elsewhere(site))
            self.flatpaks = {"org.kde.krita"}   # the Flatpak itself: not "elsewhere", its own Remove
            self.assertFalse(view.installed_elsewhere(site))

    def test_garbage_icon_keeps_the_generic_icon(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            bad = Path(tmp) / "icon"
            bad.write_bytes(b"<html>not an image</html>")
            api = FakeApi()
            api.icons["https://dl.flathub.org/icon.png"] = bad
            view = self.view(api)
            view.search("krita")
            wait_for(lambda: "Fotollection" in self.labels(view))
            settle()
            images = self.widgets(view, self.Gtk.Image)
            self.assertTrue(images)
            self.assertFalse([i for i in images if i.get_storage_type() == self.Gtk.ImageType.PAINTABLE])

    def test_good_icon_is_shown(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            good = Path(tmp) / "icon"
            good.write_bytes(png_bytes())
            api = FakeApi()
            api.icons["https://dl.flathub.org/icon.png"] = good
            view = self.view(api)
            view.search("krita")
            wait_for(lambda: any(i.get_storage_type() == self.Gtk.ImageType.PAINTABLE
                                 for i in self.widgets(view, self.Gtk.Image)))

    def test_find_apps_icons_come_from_the_loader(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            good = Path(tmp) / "icon"
            good.write_bytes(png_bytes(256, 256))
            api = FakeApi()
            api.icons["https://dl.flathub.org/icon.png"] = good
            asked: list[str] = []
            original = api.icon_file
            api.icon_file = lambda url: asked.append(url) or original(url)

            def shown() -> list:
                return [i for i in self.widgets(view, self.Gtk.Image)
                        if i.get_storage_type() == self.Gtk.ImageType.PAINTABLE]

            view = self.view(api)
            view.search("krita")
            wait_for(shown)
            self.assertEqual(48, shown()[0].get_paintable().get_intrinsic_width())   # decoded at the size shown
            view.search("krita")   # the page is drawn again
            wait_for(lambda: "Fotollection" in self.labels(view))
            wait_for(shown)
            self.assertEqual(["https://dl.flathub.org/icon.png"], asked)

    def test_a_new_search_does_not_wait_for_the_icons_of_the_page_before(self) -> None:
        from caramos_app_center.ui.icons import IconLoader

        with tempfile.TemporaryDirectory() as tmp:
            good = Path(tmp) / "icon"
            good.write_bytes(png_bytes())
            many = [site_app(f"many{n}", f"Many {n}", icon_url=f"https://dl.flathub.org/many{n}.png") for n in range(3)]
            zed = replace(ZED, icon_url="https://dl.flathub.org/zed.png")
            api = FakeApi()
            api.apps.update({"many": many, "zed": [zed]})
            api.featured_list = api.home_list = []   # no tiles before the searches
            asked: list[str] = []
            downloading, downloaded = threading.Event(), threading.Event()

            def icon_file(url):
                asked.append(url)
                if url == many[0].icon_url:   # a slow download: the other icons wait behind it
                    downloading.set()
                    downloaded.wait(10)
                return good

            api.icon_file = icon_file
            icons = IconLoader(icon_file, workers=1)
            self.addCleanup(icons.close)
            view = self.view(api, icons=icons)
            view.search("many")
            wait_for(downloading.is_set)
            view.search("zed")
            wait_for(lambda: "Zed" in self.labels(view))
            downloaded.set()
            wait_for(lambda: zed.icon_url in asked)
            settle()
            self.assertEqual([many[0].icon_url, zed.icon_url], asked)

    def test_opening_a_site_app_shows_its_page_and_back_returns(self) -> None:
        view = self.view()
        view.search("krita")
        wait_for(lambda: "Fotollection" in self.labels(view))
        view.open_app(KRITA)
        wait_for(lambda: "Rated 4.6 out of 5 from 12 reviews." in self.labels(view))
        self.assertEqual("detail", view.navigation.get_visible_page().get_tag())
        self.assertIn(("detail", "org.kde.krita"), self.api.calls)
        view.navigation.pop()
        settle(0.5)
        self.assertEqual("search", view.navigation.get_visible_page().get_tag())

    def job(self, app_id: str, percent: int, action: str = "install"):
        from caramos_app_center.ui.jobs import JobState

        return JobState("Installing Krita", percent, "", (), 0, 1, app_ids=(app_id,), action=action)

    def test_a_site_app_being_installed_shows_progress_on_its_row(self) -> None:
        from caramos_app_center.ui.search import job_app_id

        view = self.view()
        view.search("krita")
        wait_for(lambda: "Fotollection" in self.labels(view))
        view.on_job_change(self.job(job_app_id(CATALOG, KRITA), 40))
        self.assertIn("Installing… 40%", self.labels(view))
        self.assertNotIn("Install", self.buttons(view))
        view.on_job_change(self.job(job_app_id(CATALOG, KRITA), 55))
        self.assertIn("Installing… 55%", self.labels(view))
        self.assertNotIn("Installing… 40%", self.labels(view))
        view.on_job_change(None)
        view.refresh_installed()   # the job's end keeps the progress until the installed state is read again
        self.assertIn("Install", self.buttons(view))
        self.assertFalse([label for label in self.labels(view) if label.startswith("Installing")])

    def test_job_end_keeps_progress_until_installed_state_is_refreshed(self) -> None:
        from caramos_app_center.ui.search import job_app_id

        for worked in (True, False):
            with self.subTest(worked=worked):
                view = self.view()
                view.search("krita")
                wait_for(lambda: "Fotollection" in self.labels(view))
                view.open_app(KRITA)
                wait_for(lambda: "Rated 4.6 out of 5 from 12 reviews." in self.labels(view))
                page = view.navigation.get_visible_page()
                view.on_job_change(self.job(job_app_id(CATALOG, KRITA), 90))
                view.on_job_change(None)
                for widget in (view, page):
                    self.assertNotIn("Install", self.buttons(widget))
                    self.assertIn("Installing… 90%", self.labels(widget))
                if worked:
                    self.flatpaks.add("org.kde.krita")
                view.refresh_installed()
                settle(0.3)
                page = view.navigation.get_visible_page()
                self.assertFalse([t for t in self.labels(view) if t.startswith("Installing")])
                self.assertIn("Open" if worked else "Install", self.buttons(page))
                view.navigation.pop()
                settle(0.3)
                self.assertIn("Installed" if worked else "Install", self.labels(view) + self.buttons(view))

    def test_job_progress_ignores_other_apps(self) -> None:
        view = self.view()
        view.search("krita")
        wait_for(lambda: "Fotollection" in self.labels(view))
        view.on_job_change(self.job("other", 40))
        self.assertIn("Install", self.buttons(view))
        self.assertFalse([label for label in self.labels(view) if label.startswith("Installing")])

    def test_a_site_app_page_shows_progress_while_it_installs(self) -> None:
        from caramos_app_center.ui.search import job_app_id

        view = self.view()
        view.search("krita")
        wait_for(lambda: "Fotollection" in self.labels(view))
        view.open_app(KRITA)
        wait_for(lambda: "Rated 4.6 out of 5 from 12 reviews." in self.labels(view))
        page = view.navigation.get_visible_page()
        view.on_job_change(self.job(job_app_id(CATALOG, KRITA), 40))
        self.assertIn("Installing… 40%", self.labels(page))
        self.assertNotIn("Install", self.buttons(page))
        view.on_job_change(None)
        view.refresh_installed()   # the job's end keeps the progress until the installed state is read again
        self.assertIn("Install", self.buttons(page))
        self.assertNotIn("Installing… 40%", self.labels(page))

    def test_a_site_app_page_opened_during_the_job_shows_progress(self) -> None:
        from caramos_app_center.ui.search import job_app_id

        view = self.view()
        view.search("krita")
        wait_for(lambda: "Fotollection" in self.labels(view))
        view.on_job_change(self.job(job_app_id(CATALOG, KRITA), 70, "remove"))
        view.open_app(KRITA)
        wait_for(lambda: "Rated 4.6 out of 5 from 12 reviews." in self.labels(view))
        self.assertIn("Removing… 70%", self.labels(view.navigation.get_visible_page()))

    def test_a_catalog_app_page_shows_progress(self) -> None:
        view = self.view()
        view.open_catalog_app(CATALOG.app("vlc"))
        page = view.navigation.get_visible_page()
        self.assertIn("Install", self.buttons(page))
        view.on_job_change(self.job("vlc", 10))
        self.assertIn("Installing… 10%", self.labels(page))
        self.assertNotIn("Install", self.buttons(page))
        view.on_job_change(None)
        view.refresh_installed()   # the job's end keeps the progress until the installed state is read again
        self.assertIn("Install", self.buttons(page))

    def test_the_page_uses_the_icon_of_the_list_when_the_answer_has_none(self) -> None:
        from caramos_app_center.ui import search

        asked: list[str] = []
        api = FakeApi()
        api.detail = lambda slug: SiteAppDetail(replace(KRITA, icon_url=""), ())
        api.icon_file = lambda url: asked.append(url)
        view = self.view(api)
        view.open_app(KRITA)
        wait_for(lambda: asked)
        self.assertEqual([KRITA.icon_url], asked)

    def test_detail_answer_after_leaving_is_dropped(self) -> None:
        api = FakeApi()
        api.detail_hold = threading.Event()
        view = self.view(api)
        view.open_app(KRITA)
        wait_for(lambda: ("detail", "org.kde.krita") in api.calls)
        view.navigation.pop()
        settle(0.5)
        api.detail_hold.set()
        settle(0.5)
        self.assertEqual("search", view.navigation.get_visible_page().get_tag())
        self.assertNotIn("Rated 4.6 out of 5 from 12 reviews.", self.labels(view))

    def test_detail_error_shows_try_again(self) -> None:
        api = FakeApi()
        api.error = ApiError("offline")
        view = self.view(api)
        view.open_app(KRITA)
        wait_for(lambda: "Try again" in self.buttons(view.navigation.get_visible_page()))
        api.error = None
        self.click(view.navigation.get_visible_page(), "Try again")
        wait_for(lambda: "Rated 4.6 out of 5 from 12 reviews." in self.labels(view))

    def test_catalog_app_opens_the_catalog_page(self) -> None:
        api = FakeApi()
        view = self.view(api)
        view.search("zalo")
        wait_for(lambda: "Available in App Center" in self.labels(view))
        tile = next(tile for tile in self.widgets(view, self.AppTile) if hasattr(tile, "app"))
        view.open_catalog_app(tile.app)
        page = view.navigation.get_visible_page()
        self.assertEqual("detail", page.get_tag())
        self.assertIn("Strengths", self.labels(page))
        self.click(page, "Install")
        self.assertEqual([("zalo-full", "install")], self.catalog_actions)

    def test_an_install_ending_on_the_open_page_changes_its_buttons_in_place(self) -> None:
        from caramos_app_center.ui.search import job_app_id

        shots: list[str] = []
        api = FakeApi()
        api.screenshot = lambda url: shots.append(url)
        view = self.view(api)
        view.open_app(KRITA)
        wait_for(lambda: "Install" in self.buttons(view.navigation.get_visible_page()))
        wait_for(lambda: shots)
        page = view.navigation.get_visible_page()
        view.refresh_installed()   # nothing changed
        self.assertEqual(["Install"], [b for b in self.buttons(page) if b in ("Install", "Open", "Remove")])
        view.on_job_change(self.job(job_app_id(CATALOG, KRITA), 60))
        view.on_job_change(None)
        self.flatpaks = {"org.kde.krita"}
        view.refresh_installed()
        # The same page, with the buttons of an installed app: nothing is downloaded again.
        self.assertEqual(["Open", "Remove"], [b for b in self.buttons(page) if b in ("Install", "Open", "Remove")])
        settle(0.3)
        self.assertIs(page, view.navigation.get_visible_page())
        self.assertEqual(1, len(shots))

    def test_an_installed_catalog_app_has_open(self) -> None:
        # Owner check 13/12: Flathub and Ubuntu pages had Open after the install, the catalog's (recipes) did not.
        launchers = {}
        view = self.view(launcher_of=lambda app: launchers.get(app.id, ""))
        app = CATALOG.apps["telegram"]
        self.installed_ids = {"telegram"}
        view.open_catalog_app(app)
        page = view.navigation.get_visible_page()
        self.assertEqual(["Remove"], [b for b in self.buttons(page) if b in ("Install", "Open", "Remove")])
        # The scan of the computer finds its launcher a few seconds after the install: Open comes then, in place.
        launchers["telegram"] = "org.telegram.desktop.desktop"
        view.launchers_changed()
        self.assertIs(page, view.navigation.get_visible_page())
        self.assertEqual(["Open", "Remove"], [b for b in self.buttons(page) if b in ("Install", "Open", "Remove")])
        self.click(page, "Open")
        self.assertEqual([("telegram", "open")], self.catalog_actions)

    def test_refresh_keeps_a_catalog_page(self) -> None:
        view = self.view()
        app = CATALOG.apps["telegram"]
        view.open_catalog_app(app)
        page = view.navigation.get_visible_page()
        view.refresh_installed()
        self.assertIs(page, view.navigation.get_visible_page())
        self.assertIn("Install", self.buttons(page))
        self.installed_ids = {"telegram"}
        view.refresh_installed()
        self.assertIs(page, view.navigation.get_visible_page())
        self.assertIn("Remove", self.buttons(page))
        self.assertNotIn("Install", self.buttons(page))


@NEEDS_DISPLAY
class SiteDetailTests(GtkCase):
    def page(self, app, *, installed=False, **kwargs):
        from caramos_app_center.ui import site_detail

        self.actions: list[str] = []
        page = site_detail.SiteDetailPage(SiteAppDetail(app, kwargs.pop("shots", ())), installed=installed,
                                          on_action=self.actions.append, **kwargs)
        window = self.Gtk.Window()
        window.set_child(self.Adw.NavigationView())
        window.get_child().add(page)
        self.addCleanup(window.destroy)
        return page

    def test_no_flatpak_id_offers_download_page(self) -> None:
        from caramos_app_center.ui import site_detail

        opened: list[str] = []
        with patch.object(site_detail, "open_uri", lambda widget, uri: opened.append(uri)):
            page = self.page(FOTO)
            self.assertIn("Open the download page", self.buttons(page))
            self.assertNotIn("Install", self.buttons(page))
            self.assertIn("The App Center cannot install this app yet. The developer's page explains how to "
                          "install it.", self.labels(page))
            self.click(page, "Open the download page")
        self.assertEqual(["https://foto.example/download"], opened)
        self.assertEqual([], self.actions)

    def test_download_page_falls_back_to_the_website(self) -> None:
        from caramos_app_center.ui import site_detail

        opened: list[str] = []
        app = replace(FOTO, download_url="")
        with patch.object(site_detail, "open_uri", lambda widget, uri: opened.append(uri)):
            self.click(self.page(app), "Open the download page")
        self.assertEqual(["https://foto.example"], opened)

    def test_app_without_any_page_has_no_button(self) -> None:
        page = self.page(site_app("x", "X"))
        self.assertNotIn("Open the download page", self.buttons(page))

    def test_flatpak_app_installs_from_flathub(self) -> None:
        page = self.page(KRITA)
        self.assertIn("Install", self.buttons(page))
        self.assertNotIn("Open the download page", self.buttons(page))
        self.click(page, "Install")
        self.assertEqual(["install"], self.actions)

    def test_installed_app_opens_and_removes(self) -> None:
        page = self.page(KRITA, installed=True)
        self.assertNotIn("Install", self.buttons(page))
        self.click(page, "Open")
        self.click(page, "Remove")
        self.assertEqual(["open", "remove"], self.actions)

    def test_developer_license_rating_sentences(self) -> None:
        page = self.page(KRITA)
        self.assertIn("By KDE, licensed GPL-3.0.", self.labels(page))
        self.assertIn("Rated 4.6 out of 5 from 12 reviews.", self.labels(page))
        only_license = self.page(replace(KRITA, developer=""))
        self.assertIn("Licensed GPL-3.0.", self.labels(only_license))
        only_developer = self.page(replace(KRITA, license=""))
        self.assertIn("By KDE.", self.labels(only_developer))
        neither = self.page(replace(KRITA, license="", developer="", rating=None, review_count=0))
        self.assertFalse([text for text in self.labels(neither) if text.startswith(("By", "Licensed", "Rated"))])
        one = self.page(replace(KRITA, rating=5.0, review_count=1))
        self.assertIn("Rated 5.0 out of 5 from 1 review.", self.labels(one))

    def test_size_comes_from_flathub_in_a_thread(self) -> None:
        from caramos_app_center.flathub import FlathubApp

        gate = threading.Event()

        def fetch(app_id):
            gate.wait(10)
            return FlathubApp(id=app_id, name="Krita", summary="", developer="", licence="", free=True, icon_url="",
                              homepage="", download_size=0, installed_size=300_000_000, runtime="", verified=True,
                              end_of_life=False)

        page = self.page(KRITA, fetch_size=fetch)
        self.assertNotIn("From Flathub, about 300 MB.", self.labels(page))   # the page is already usable
        gate.set()
        wait_for(lambda: "From Flathub, about 300 MB." in self.labels(page))

    def test_an_app_installed_another_way_says_so_instead_of_the_flathub_size(self) -> None:
        # Flameshot comes with CaramOS as a package: its page said "From Flathub, about 7 MB." (2026-12-11).
        asked: list[str] = []
        page = self.page(KRITA, installed=True, elsewhere=True, fetch_size=asked.append)
        self.assertIn("Already installed, not from Flathub.", self.labels(page))
        self.assertEqual([], asked)
        self.assertIn("Remove", self.buttons(page))

    def test_the_page_follows_when_the_other_copy_is_removed(self) -> None:
        # Seen on 26/12/2026: Flameshot's package was removed and its page went on saying that it was here.
        asked: list[str] = []
        page = self.page(KRITA, installed=True, elsewhere=True, fetch_size=asked.append)
        page.set_job(None, installed=False, elsewhere=False)
        self.assertNotIn("Already installed, not from Flathub.",
                         [label.get_label() for label in self.widgets(page, self.Gtk.Label) if label.get_visible()])
        self.assertIn("Install", self.buttons(page))
        self.assertNotIn("Remove", self.buttons(page))
        wait_for(lambda: asked == ["org.kde.krita"])   # the size of the copy that Install would bring
        page.set_job(None, installed=True, elsewhere=True)
        self.assertIn("Already installed, not from Flathub.", self.labels(page))

    def test_size_failure_says_nothing(self) -> None:
        from caramos_app_center.flathub import FlathubError

        def fetch(app_id):
            raise FlathubError("network")

        page = self.page(KRITA, fetch_size=fetch)
        settle()
        self.assertFalse([text for text in self.labels(page) if text.startswith("From Flathub")])

    def test_links(self) -> None:
        from caramos_app_center.ui import site_detail

        opened: list[str] = []
        page = self.page(KRITA)
        self.assertEqual(["Website", "Source code", "See it on the VNLF apps site"],
                         [text for text in self.labels(page) if text in ("Website", "Source code",
                                                                         "See it on the VNLF apps site")])
        rows = [row for row in self.widgets(page, self.Gtk.ListBoxRow) if row.get_activatable()]
        with patch.object(site_detail, "open_uri", lambda widget, uri: opened.append(uri)):
            for row in rows:
                row.activate()
        self.assertEqual(["https://krita.org", "https://invent.kde.org/graphics/krita",
                          apps_api.SITE_APP_URL.format(slug="org.kde.krita")], opened)
        # An app without a website or source code has only the site link.
        bare = self.page(site_app("bare", "Bare"))
        self.assertNotIn("Website", self.labels(bare))
        self.assertNotIn("Source code", self.labels(bare))
        self.assertIn("See it on the VNLF apps site", self.labels(bare))

    def test_description_is_plain_text(self) -> None:
        page = self.page(replace(KRITA, description="<p>First &amp; best.</p><p>Second <b>line</b>.</p>"))
        texts = self.labels(page)
        self.assertIn("About", texts)
        self.assertIn("First & best.\n\nSecond line.", texts)
        self.assertFalse([text for text in texts if "<" in text])

    def test_screenshots_in_a_carousel_garbage_is_skipped(self) -> None:
        shots = {"https://dl.flathub.org/a.png": b"<html>nope</html>", "https://dl.flathub.org/b.png": png_bytes(),
                 "https://dl.flathub.org/c.png": None}
        page = self.page(KRITA, shots=tuple(shots), fetch_shot=shots.get)
        carousel = self.widgets(page, self.Adw.Carousel)[0]
        wait_for(lambda: carousel.get_n_pages() == 1)
        settle()
        self.assertEqual(1, carousel.get_n_pages())
        self.assertTrue(carousel.get_parent().get_visible())

    def test_no_screenshots_hides_the_carousel(self) -> None:
        page = self.page(KRITA, shots=("https://dl.flathub.org/a.png",), fetch_shot=lambda url: b"garbage")
        settle()
        carousel = self.widgets(page, self.Adw.Carousel)[0]
        self.assertEqual(0, carousel.get_n_pages())
        self.assertFalse(carousel.get_parent().get_visible())

    def test_garbage_icon_keeps_the_generic_icon(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            bad = Path(tmp) / "icon"
            bad.write_bytes(b"\x00\x01garbage")
            page = self.page(KRITA, fetch_icon=lambda url: bad)
            settle()
            images = self.widgets(page, self.Gtk.Image)
            self.assertTrue(images)
            self.assertFalse([i for i in images if i.get_storage_type() == self.Gtk.ImageType.PAINTABLE])

    def test_page_title_is_the_app_name(self) -> None:
        self.assertEqual("Krita", self.page(KRITA).get_title())

    def test_a_page_opened_again_reads_its_icon_again(self) -> None:
        """Owner 13/12: the page holds its icon while open; the window's loader does not keep it after."""

        from caramos_app_center.ui.icons import IconLoader

        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "icon"
            path.write_bytes(png_bytes(128, 128))
            fetched: list[str] = []
            icons = IconLoader(lambda url: fetched.append(url) or path)
            self.addCleanup(icons.close)
            first = self.page(KRITA, icons=icons)
            wait_for(lambda: first.icon.get_storage_type() == self.Gtk.ImageType.PAINTABLE)
            again = self.page(KRITA, icons=icons)
            wait_for(lambda: again.icon.get_storage_type() == self.Gtk.ImageType.PAINTABLE)
            self.assertEqual([KRITA.icon_url] * 2, fetched)


@NEEDS_DISPLAY
class WindowSearchTests(GtkCase):
    """The window's side: the section, the picker's links, the install of a site app."""

    @classmethod
    def setUpClass(cls) -> None:
        super().setUpClass()
        from gi.repository import Adw, Gio

        cls.application = Adw.Application(application_id=f"net.vietnamlinuxfamily.{cls.__name__}{os.getpid()}",
                                          flags=Gio.ApplicationFlags.NON_UNIQUE)
        cls.application.register(None)

    def setUp(self) -> None:
        super().setUp()
        from caramos_app_center.ui import search
        from caramos_app_center.ui import window as window_module
        from caramos_app_center.ui.inventory_store import InventoryStore

        self._original_apps_api = window_module.MainWindow._apps_api
        self.window_module = window_module
        home = tempfile.TemporaryDirectory()
        self.addCleanup(home.cleanup)
        self.api = FakeApi()
        self.addCleanup(self.api.pool.shutdown, wait=True)
        self.api.apps[""] = [FOTO]
        # No scan of this computer (Installed asks for one when it opens), no Flathub request from an app's page.
        for patcher in (patch.dict(os.environ, {"HOME": home.name}),
                        patch.object(window_module.MainWindow, "_detect_installed", lambda self: None),
                        patch.object(window_module.MainWindow, "_online", lambda self: True),
                        patch.object(window_module.MainWindow, "_apps_api", lambda _window: self.api),
                        patch.object(window_module.MainWindow, "_count_help", lambda self: None),
                        patch.object(window_module, "installed_apps", lambda catalog: set()),
                        patch.object(window_module, "installed_flatpaks", lambda: {"org.kde.krita"}),
                        patch.object(InventoryStore, "load", lambda store, *, ram=False, updates="local": None),
                        patch.object(search, "fetch_app", lambda app_id: None)):
            patcher.start()
            self.addCleanup(patcher.stop)
        window = window_module.MainWindow(self.application, CATALOG, first_run=False)
        self.addCleanup(window.destroy)
        self.window = window

    def test_a_link_opens_the_app_s_page_in_find_apps(self) -> None:
        # Owner check 13/12: a caramos-app:// link's page had no title and no back button, and the sidebar still said
        # Suggestions. It is an app's page of Find apps now: the title, Back to Find apps, the sidebar on Find apps.
        self.window._on_detected(set())
        self.window.show_section("history")
        self.window.open_link("caramos-app://install/telegram")
        self.assertEqual("search", self.window.section)
        self.assertEqual("search", self.window.sidebar.listbox.get_selected_row().section)
        page = self.window.search_view.navigation.get_visible_page()
        self.assertEqual(("detail", "Telegram"), (page.get_tag(), page.get_title()))
        self.assertIn("Install", self.buttons(page))
        self.window.search_view.navigation.pop()
        self.assertEqual("search", self.window.search_view.navigation.get_visible_page().get_tag())
        self.assertEqual("search", self.window.section)

    def test_back_from_a_link_s_page_goes_where_the_link_came_from(self) -> None:
        self.window._on_detected(set())
        self.window.show_section("requests")
        self.window.open_link("caramos-app://install/telegram", back="requests")
        self.assertEqual("search", self.window.section)
        self.window.search_view.navigation.pop()
        self.assertEqual("requests", self.window.section)
        # From the picker: back to the picker, with its choices.
        self.window.show_section("suggest")
        self.window.open_link("caramos-app://install/telegram")
        self.window.search_view.navigation.pop()
        self.assertEqual(("suggest", "wizard"), (self.window.section, self.window.stack.get_visible_child_name()))

    def test_open_of_a_catalog_app_starts_its_launcher(self) -> None:
        launched = []
        self.window._launch = lambda desktop_id, subject=None: launched.append((desktop_id, subject.app_id))
        app = CATALOG.apps["telegram"]
        with patch.object(self.window, "catalog_launcher", lambda app_: "org.telegram.desktop.desktop"):
            self.window._store_action(app, "open")
        self.assertEqual([("org.telegram.desktop.desktop", "telegram")], launched)

    def launcher(self, command: str):
        from gi.repository import Gio, GLib

        keyfile = GLib.KeyFile()
        data = f"[Desktop Entry]\nType=Application\nName=WordGrinder\nExec={command}\n"
        keyfile.load_from_data(data, len(data.encode()), GLib.KeyFileFlags.NONE)
        return Gio.DesktopAppInfo.new_from_keyfile(keyfile)

    def test_an_app_that_stops_with_an_error_at_once_gets_a_notice_with_report(self) -> None:
        # Owner check 13/12: WordGrinder's window build closed as it opened, and nothing said so.
        toasts, reports = [], []
        app = CATALOG.apps["telegram"]
        with patch.object(self.window_module, "_desktop_app", lambda desktop_id: self.launcher(
                "sh -c 'echo cannot open display >&2; exit 3'")), \
                patch.object(self.window.toasts, "add_toast", toasts.append), \
                patch.object(self.window, "report_app", lambda subject, **failure: reports.append((subject, failure))):
            self.window._launch("wordgrinder.desktop", app_reports.subject_of_app(app))
            wait_for(lambda: toasts)
            toast, = toasts
            self.assertEqual("Telegram closed as soon as it opened.", toast.get_title())
            self.assertEqual("Report", toast.get_button_label())
            toast.emit("button-clicked")
        (subject, failure), = reports
        # The launcher opened first, then the app's own: Report this app reads what the newest of them printed.
        self.assertEqual(("telegram", ("wordgrinder.desktop", "telegram.desktop")), (subject.app_id, subject.desktop_ids))
        self.assertEqual({"kind": "broken", "error": "exited with code 3"}, failure)
        self.assertEqual(["cannot open display"], app_logs.launch_tail(subject.desktop_ids))

    def test_a_launcher_that_exits_0_at_once_gets_no_notice(self) -> None:
        toasts = []
        with patch.object(self.window_module, "_desktop_app", lambda desktop_id: self.launcher("true")), \
                patch.object(self.window.toasts, "add_toast", toasts.append):
            self.window._launch("handover.desktop")
            self.assertEqual(1, self.window.launches_watched)
            wait_for(lambda: self.window.launches_watched == 0)   # the watch saw it end
        self.assertEqual([], toasts)

    def test_a_failure_s_toast_says_it_plainly_and_keeps_the_reason_for_report(self) -> None:
        # Final pass 13/12: "Could not install OpenCode: Download interrupted (curl exit -15), trying again (3/5)".
        app = CATALOG.apps["telegram"]
        results = {"telegram": (False, "Download interrupted (curl exit -15), trying again (3/5)")}
        toast = self.window._result_toast(app, "install", results)
        self.assertEqual("Telegram was not installed", toast.get_title())
        self.assertEqual("Report", toast.get_button_label())
        self.assertEqual("Could not remove Telegram", self.window._result_toast(app, "remove", results).get_title())
        reported = []
        with patch.object(self.window, "report_app", lambda subject, **failure: reported.append(failure["error"])):
            toast.emit("button-clicked")
        self.assertEqual(["Download interrupted (curl exit -15), trying again (3/5)"], reported)

    def test_the_toast_of_an_install_has_open(self) -> None:
        app = CATALOG.apps["telegram"]
        with patch.object(self.window, "catalog_launcher", lambda app_: "org.telegram.desktop.desktop"):
            toast = self.window._result_toast(app, "install", {"telegram": (True, "")})
        self.assertEqual("Open", toast.get_button_label())
        self.assertEqual(0, toast.get_timeout())   # round 2: user elsewhere (the test window is not active), it stays
        with patch.object(self.window, "catalog_launcher", lambda app_: "org.telegram.desktop.desktop"), \
                patch.object(self.window, "is_active", lambda: True):
            seen = self.window._result_toast(app, "install", {"telegram": (True, "")})
        self.assertEqual(6, seen.get_timeout())   # seen as it came: it goes
        with patch.object(self.window, "catalog_launcher", lambda app_: ""):
            toast = self.window._result_toast(app, "install", {"telegram": (True, "")})
        self.assertIsNone(toast.get_button_label())

    def test_the_notification_after_a_closed_window_s_install_has_open(self) -> None:
        # The window was closed while one app installed: the notification has Open, from a process of its own, since
        # the App Center quits.
        app = CATALOG.apps["telegram"]
        self.window.last_apps = [app]
        self.window.running_action = "install"
        started = []
        with patch.object(self.window, "catalog_launcher", lambda app_: "org.telegram.desktop.desktop"), \
                patch.object(self.window_module.subprocess, "Popen", lambda args, **kw: started.append(args)), \
                patch.object(self.application, "send_notification", lambda *a: self.fail("one app: notify-send")), \
                patch.object(self.application, "release", lambda: None):
            self.window._notify_and_quit({"telegram": (True, "")})
        self.assertEqual(1, len(started))
        self.assertIn("caramos_app_center.notify_open", started[0])
        self.assertEqual("org.telegram.desktop.desktop", started[0][-1])
        self.assertIn("Telegram is installed", started[0])

    def test_the_section_is_built_when_first_opened(self) -> None:
        self.assertIsNone(self.window.search_view)
        self.assertEqual([], self.api.calls)
        self.window.show_section("search")
        self.assertIs(self.window.search_view, self.window.sections.get_visible_child())
        wait_for(lambda: ("featured",) in self.api.calls)
        wait_for(lambda: self.window.flatpaks == {"org.kde.krita"})

    def test_the_pickers_find_other_apps_opens_find_apps_with_the_cursor_in_the_box(self) -> None:
        self.window._on_detected(set())
        self.assertEqual("wizard", self.window.stack.get_visible_child_name())
        self.window.wizard.on_find()
        self.assertEqual("search", self.window.section)
        self.assertIsNotNone(self.window.search_view)
        wait_for(lambda: ("featured",) in self.api.calls)

    def typing_controllers(self, widget) -> list:
        """The key controllers of widget that send typing to Find apps (named for the inspector)."""

        return [controller for controller in widget.observe_controllers()
                if isinstance(controller, self.Gtk.EventControllerKey) and controller.get_name() == "search-typing"]

    def press(self, keyval: int, state=None) -> bool:
        """A key-pressed emitted on the window's typing controller: no key event comes with it, so Find apps gets the
        key's character as text."""

        from gi.repository import Gdk

        controller, = self.typing_controllers(self.window)
        return controller.emit("key-pressed", keyval, 0, Gdk.ModifierType(0) if state is None else state)

    def keyboard(self):
        """Real keys (XTEST; the test skips without it) for the window, shown on the picker with the X server's
        keyboard."""

        from x11_input import Keyboard

        keyboard = Keyboard()
        self.addCleanup(keyboard.close)
        self.window._on_detected(set())
        self.window.present()
        wait_for(lambda: self.window.get_mapped() and self.window.get_surface().get_mapped())
        keyboard.focus(self.window)
        wait_for(self.window.is_active)
        return keyboard

    def find_other_apps(self):
        return next(button for button in self.widgets(self.window.wizard, self.Gtk.Button)
                    if button.get_label() == "Find other apps")

    def drawn_and_idle(self, window) -> None:
        """Wait for window, shown, to draw a frame, then for the main loop to run out of work: an idle of low priority
        runs only after the default ones waiting by then, such as one added when that frame was drawn."""

        from gi.repository import GLib

        drawn: list[bool] = []
        idle: list[bool] = []
        clock = window.get_frame_clock()
        handler = clock.connect("after-paint", lambda _clock: drawn.append(True))
        window.queue_draw()
        wait_for(lambda: drawn)
        clock.disconnect(handler)

        def done() -> bool:
            idle.append(True)
            return False

        GLib.idle_add(done, priority=GLib.PRIORITY_LOW)
        wait_for(lambda: idle)

    def test_a_key_typed_on_the_picker_searches_every_category(self) -> None:
        from gi.repository import Gdk

        self.window._on_detected(set())
        self.assertTrue(self.press(Gdk.KEY_v))
        self.assertEqual("search", self.window.section)
        self.assertEqual("v", self.window.search_view.entry.get_text())
        wait_for(lambda: ("search", "v", "", 1) in self.api.calls)

    def test_typing_on_suggestions_searches_find_apps(self) -> None:
        """A printable key, not a space, with no Control, Alt or Super, and no text box focused."""

        from gi.repository import Gdk

        self.window._on_detected(set())
        for state in (Gdk.ModifierType.CONTROL_MASK, Gdk.ModifierType.ALT_MASK, Gdk.ModifierType.SUPER_MASK):
            self.assertFalse(self.press(Gdk.KEY_v, state))
        for keyval in (Gdk.KEY_space, Gdk.KEY_Return, Gdk.KEY_Tab, Gdk.KEY_Down):   # they keep their keyboard meaning
            self.assertFalse(self.press(keyval))
        text_box = self.Gtk.Entry()
        self.window.sidebar.append(text_box)   # a text box where a key could otherwise start the search
        self.window.set_focus(text_box)
        self.assertIsInstance(self.window.get_focus(), self.Gtk.Editable)
        self.assertFalse(self.press(Gdk.KEY_v))
        self.window.set_focus(None)
        self.assertEqual("suggest", self.window.section)
        self.assertTrue(self.press(Gdk.KEY_v))
        self.assertEqual(("search", "v"), (self.window.section, self.window.search_view.entry.get_text()))

    def test_a_key_searches_with_the_focus_in_the_picker_in_the_sidebar_or_nowhere(self) -> None:
        """A click on the sidebar leaves the focus there, and a click on the page's empty space does not move it."""

        from gi.repository import Gdk

        self.window._on_detected(set())
        places = {"picker": self.find_other_apps(), "sidebar": self.window.sidebar.rows["suggest"], "nowhere": None}
        for (where, widget), keyval in zip(places.items(), (Gdk.KEY_p, Gdk.KEY_s, Gdk.KEY_n)):
            with self.subTest(where):
                self.window.show_section("suggest")
                self.window.set_focus(widget)
                self.assertIs(widget, self.window.get_focus())
                self.assertTrue(self.press(keyval))
                self.assertEqual("search", self.window.section)
                self.assertEqual(chr(keyval), self.window.search_view.entry.get_text())

    def test_a_key_does_not_search_from_a_dialog_a_popover_or_another_page(self) -> None:
        from gi.repository import Adw, Gdk

        self.window._on_detected(set())
        self.window.present()
        wait_for(self.window.get_mapped)
        # Find apps is built behind the picker once the picker is drawn: no key below may start a search in it.
        wait_for(lambda: self.window.search_view is not None)
        started: list[str] = []
        for name in ("start_search", "start_typing"):
            method = getattr(self.window.search_view, name)
            setattr(self.window.search_view, name,
                    lambda *args, method=method, name=name: started.append(name) or method(*args))
        # A dialog over the picker (its warnings and the removal ask in one), with the focus in it.
        dialog = Adw.AlertDialog(heading="Remove VLC?")
        dialog.add_response("cancel", "Cancel")
        dialog.present(self.window)
        wait_for(lambda: self.window.get_focus() is not None
                 and self.window.get_focus().get_ancestor(Adw.Dialog) is dialog)
        self.assertFalse(self.press(Gdk.KEY_v))
        self.window.set_focus(None)   # open, and not focused yet
        self.assertFalse(self.press(Gdk.KEY_v))
        dialog.force_close()
        wait_for(lambda: self.window.get_visible_dialog() is None)
        # The sidebar's menu, open, with the focus in it.
        menu = self.widgets(self.window.sidebar, self.Gtk.MenuButton)[0]
        menu.popup()
        popover = menu.get_popover()
        wait_for(lambda: self.window.get_focus() is not None
                 and self.window.get_focus().get_ancestor(self.Gtk.Popover) is popover)
        self.assertFalse(self.press(Gdk.KEY_v))
        menu.popdown()
        # A toast's button: neither the picker nor the sidebar.
        self.window.toasts.add_toast(Adw.Toast(title="Done", button_label="Undo"))
        wait_for(lambda: [button for button in self.widgets(self.window.toasts, self.Gtk.Button)
                          if button.get_label() == "Undo" and button.get_mapped()])
        undo, = [button for button in self.widgets(self.window.toasts, self.Gtk.Button) if button.get_label() == "Undo"]
        self.window.set_focus(undo)
        self.assertIs(undo, self.window.get_focus())
        self.assertFalse(self.press(Gdk.KEY_v))
        self.window.set_focus(None)
        # A window folded into one column, showing the sidebar as its page.
        self.window.split.set_collapsed(True)
        self.window.split.set_show_content(False)
        self.assertFalse(self.press(Gdk.KEY_v))
        self.window.split.set_show_content(True)
        self.window.split.set_collapsed(False)
        # Another section.
        self.window.show_section("installed")
        self.assertFalse(self.press(Gdk.KEY_v))
        self.assertEqual("installed", self.window.section)
        # Suggestions during a job of the picker: the install page.
        with patch.object(self.window_module.InstallView, "start", lambda view: None):
            self.window._install_from_wizard(["vlc"])
        self.assertEqual(("suggest", "install"), (self.window.section, self.window.stack.get_visible_child_name()))
        self.assertFalse(self.press(Gdk.KEY_v))
        self.assertEqual(("suggest", "install"), (self.window.section, self.window.stack.get_visible_child_name()))
        self.assertEqual([], started)   # no case started a search
        self.assertEqual("", self.window.search_view.entry.get_text())

    def test_one_typing_controller_for_the_window_however_often_the_picker_is_built(self) -> None:
        from gi.repository import Gdk

        self.window._on_detected(set())
        self.window.show_wizard()
        self.window.show_wizard(selection={})
        self.assertEqual(1, len(self.typing_controllers(self.window)))
        self.assertEqual([], [controller for controller in self.window.wizard.observe_controllers()
                              if isinstance(controller, self.Gtk.EventControllerKey)])
        self.assertTrue(self.press(Gdk.KEY_v))
        self.assertEqual("v", self.window.search_view.entry.get_text())

    def test_find_apps_is_built_behind_the_picker_once_the_picker_is_drawn(self) -> None:
        """Built by the first key typed on the picker, Find apps' box would be given that key at once, before an input
        method module (Fcitx, IBus) has set up its own context over D-Bus. So it is built behind the picker once the
        picker is drawn, with its box realized, which is when GTK makes the box's input method context. Nothing on
        screen changes."""

        first_frame: list = []

        def realized(window) -> None:
            def drawn(_clock) -> None:
                if not first_frame:
                    first_frame.append((window.search_view, window.get_focus()))

            window.get_frame_clock().connect("after-paint", drawn)

        self.window.connect("realize", realized)
        self.window._on_detected(set())
        self.assertIsNone(self.window.search_view)   # not with the window
        title = self.window.content.get_title()
        self.window.present()
        wait_for(lambda: first_frame and self.window.search_view is not None)
        (view, focus), = first_frame
        self.assertIsNone(view)   # nor with its first frame: after it
        self.assertEqual("suggest", self.window.section)
        self.assertIs(self.window.stack, self.window.sections.get_visible_child())
        self.assertIs(self.window.wizard, self.window.stack.get_visible_child())
        self.assertIs(self.window.sidebar.rows["suggest"], self.window.sidebar.listbox.get_selected_row())
        self.assertEqual(title, self.window.content.get_title())
        self.assertTrue(self.window.split.get_show_content())
        self.assertIs(focus, self.window.get_focus())
        box = self.window.search_view.entry.get_delegate()
        self.assertTrue(box.get_realized())
        self.assertFalse(box.get_mapped())
        self.assertEqual("", box.get_text())

    def test_the_box_has_its_input_method_context_before_the_first_key(self) -> None:
        """The context of the input method module exists, with the box as its client, before any key: GTK makes it when
        the box is realized. A module that answers at once stands in for Fcitx or IBus, as the default input method."""

        telex = fake_telex()
        settings = self.Gtk.Settings.get_default()
        self.addCleanup(settings.set_property, "gtk-im-module", settings.get_property("gtk-im-module"))
        environment = patch.dict(os.environ)
        environment.start()
        self.addCleanup(environment.stop)
        os.environ.pop("GTK_IM_MODULE", None)   # it would come before the settings
        settings.set_property("gtk-im-module", TELEX)
        telex.clients.clear()
        self.window._on_detected(set())
        self.window.present()
        wait_for(lambda: self.window.search_view is not None)
        self.assertIn(self.window.search_view.entry.get_delegate(), telex.clients)

    def test_a_window_opened_on_another_section_builds_find_apps_when_the_picker_shows(self) -> None:
        """Not with the window: one opened on Installed or Updates builds Find apps behind the picker once the picker is
        on screen, after the crossfade to it (built during it, it would stall it)."""

        for name in ("installed", "updates"):
            with self.subTest(name):
                window = self.window_module.MainWindow(self.application, CATALOG, first_run=False, page=name)
                self.addCleanup(window.destroy)
                window._on_detected(set())
                window.present()
                wait_for(window.get_mapped)
                self.drawn_and_idle(window)
                self.assertIsNone(window.search_view)
                crossfading: list[bool] = []

                def added(pages, position, _removed, count, window=window, crossfading=crossfading) -> None:
                    for page in (pages.get_item(position + i) for i in range(count)):
                        if page.get_name() == "search":
                            crossfading.append(window.stack.get_transition_running())

                pages = window.sections.get_pages()   # the stack keeps no reference to this model
                pages.connect("items-changed", added)
                window.show_section("suggest")
                wait_for(lambda: window.search_view is not None)
                self.assertEqual([False], crossfading)
                self.assertEqual("suggest", window.section)
                self.assertIs(window.wizard, window.stack.get_visible_child())
                self.assertIs(window.sidebar.rows["suggest"], window.sidebar.listbox.get_selected_row())
                self.assertTrue(window.search_view.entry.get_delegate().get_realized())

    def test_find_apps_is_built_behind_the_picker_once(self) -> None:
        """The picker shows again (after another section) and is built again (after a job): Find apps stays the one
        built the first time."""

        self.window._on_detected(set())
        self.window.present()
        wait_for(lambda: self.window.search_view is not None)
        view = self.window.search_view
        self.window.show_section("installed")
        self.window.show_section("suggest")
        self.window.show_wizard(selection={})
        self.drawn_and_idle(self.window)
        self.assertIs(view, self.window.search_view)
        self.assertIs(view, self.window.sections.get_child_by_name("search"))

    def test_a_window_not_on_screen_builds_nothing_behind_the_picker(self) -> None:
        """The build waits for the picker's first frame, then for an idle: a window closed by then (its API and icon
        pools shut down) or hidden for a job builds nothing; the picker asks again when it shows."""

        self.window._on_detected(set())
        self.window._build_find_apps()
        self.assertIsNone(self.window.search_view)

    def test_keys_typed_fast_on_the_picker_reach_find_apps_in_their_order(self) -> None:
        """Two real keys typed at once on the picker, Find apps built behind it: both reach its box in their order, the
        cursor after them, and one search asks for both."""

        keyboard = self.keyboard()
        wait_for(lambda: self.window.search_view is not None)
        self.find_other_apps().grab_focus()
        keyboard.type_text("za")
        wait_for(lambda: self.window.section == "search" and len(self.window.search_view.entry.get_text()) == 2)
        entry = self.window.search_view.entry
        self.assertEqual(("search", "za", 2), (self.window.section, entry.get_text(), entry.get_position()))
        wait_for(lambda: ("search", "za", "", 1) in self.api.calls)
        self.assertNotIn(("search", "z", "", 1), self.api.calls)

    def test_keys_typed_before_find_apps_is_built_reach_it_in_their_order(self) -> None:
        """The same with keys typed before the picker has built Find apps behind it (here it never does): the first key
        builds it."""

        with patch.object(self.window_module.MainWindow, "_on_picker_map", lambda window, picker: None):
            keyboard = self.keyboard()
            self.find_other_apps().grab_focus()
            self.assertIsNone(self.window.search_view)
            keyboard.type_text("za")
            wait_for(lambda: self.window.search_view is not None
                     and len(self.window.search_view.entry.get_text()) == 2)
            entry = self.window.search_view.entry
            self.assertEqual(("search", "za", 2), (self.window.section, entry.get_text(), entry.get_position()))
            wait_for(lambda: ("search", "za", "", 1) in self.api.calls)
            self.assertNotIn(("search", "z", "", 1), self.api.calls)

    def test_the_first_key_typed_on_the_picker_goes_through_the_input_method(self) -> None:
        """The key that opens Find apps reaches the box as a key, through its input method like the keys after it: with
        Telex, "dd" typed on the picker gives "đ"."""

        telex = fake_telex()
        keyboard = self.keyboard()
        wait_for(lambda: self.window.search_view is not None)   # built behind the picker
        view = self.window.search_view
        view.entry.get_delegate().set_property("im-module", TELEX)
        self.find_other_apps().grab_focus()
        telex.keys.clear()
        keyboard.type_text("dd")
        # Both keys handled: the input method had both, or only the second when the first went in as text.
        wait_for(lambda: len(telex.keys) == 2 or (telex.keys and view.entry.get_text()))
        self.assertEqual(["d", "d"], telex.keys)
        self.assertEqual(("search", "đ"), (self.window.section, view.entry.get_text()))

    def test_a_word_typed_on_the_picker_that_the_input_method_holds_is_searched(self) -> None:
        """Lotus holds the letters typed on the picker as the preedit of the Find apps box, the first one included: Find
        apps searches them all the same, while the box's text stays empty and Lotus still holds the whole word (nothing
        reset it or made it commit)."""

        telex = fake_lotus(self)
        keyboard = self.keyboard()
        wait_for(lambda: self.window.search_view is not None)   # built behind the picker
        view = self.window.search_view
        text = view.entry.get_delegate()
        text.set_property("im-module", TELEX)
        self.find_other_apps().grab_focus()
        telex.keys.clear()
        keyboard.type_text("zalo")
        wait_for(lambda: ("search", "zalo", "", 1) in self.api.calls)
        self.assertEqual(list("zalo"), telex.keys)
        self.assertEqual(("search", ""), (self.window.section, view.entry.get_text()))
        self.assertEqual([("search", "zalo", "", 1)], [call for call in self.api.calls if call[0] == "search"])
        lotus = next(context for context in reversed(telex.contexts) if context.client is text)
        self.assertEqual("zalo", lotus.word)

    def test_escape_leaves_no_word_the_input_method_held(self) -> None:
        """Escape empties the Find apps box. The box's text widget resets its input method first, which drops the word
        it held (Fcitx5 commits it, and the box then empties its text): Find apps goes back to its start page, and the
        old word is not searched again."""

        telex = fake_lotus(self)
        keyboard = self.keyboard()
        wait_for(lambda: self.window.search_view is not None)   # built behind the picker
        view = self.window.search_view
        text = view.entry.get_delegate()
        text.set_property("im-module", TELEX)
        self.find_other_apps().grab_focus()
        keyboard.type_text("zalo")
        wait_for(lambda: ("search", "zalo", "", 1) in self.api.calls)
        wait_for(lambda: "Do hoa" not in self.labels(view.stack.get_visible_child()))   # its answer is shown
        lotus = next(context for context in reversed(telex.contexts) if context.client is text)
        keyboard.tap("Escape")
        wait_for(lambda: view.query == "" and not view._timer)
        self.assertEqual(("", "", ""), (lotus.word, view.preedit.word, view.entry.get_text()))
        wait_for(lambda: "Do hoa" in self.labels(view.stack.get_visible_child()))   # the start page
        self.assertEqual([("search", "zalo", "", 1)], [call for call in self.api.calls if call[0] == "search"])

    def test_a_real_key_typed_with_the_focus_in_the_sidebar_or_nowhere_reaches_find_apps(self) -> None:
        keyboard = self.keyboard()
        self.window.sidebar.rows["suggest"].grab_focus()   # where a click on Suggestions leaves it
        keyboard.type_text("v")
        wait_for(lambda: self.window.search_view is not None and self.window.search_view.entry.get_text() == "v")
        self.assertEqual("search", self.window.section)
        self.window.show_section("suggest")
        self.window.set_focus(None)
        keyboard.type_text("w")
        wait_for(lambda: self.window.section == "search" and self.window.search_view.entry.get_text() == "w")

    def test_find_apps_clicked_in_the_sidebar_takes_the_typing_and_the_arrow_keys_stay_in_the_sidebar(self) -> None:
        """A click on Find apps left the focus on its row, outside the search page: what the person typed then went
        nowhere. The arrow keys only pass the row: the keys stay in the sidebar."""

        keyboard = self.keyboard()
        sidebar = self.window.sidebar
        sidebar.rows["installed"].grab_focus()
        sidebar.listbox.select_row(sidebar.rows["search"])   # as the arrow keys do
        wait_for(lambda: self.window.section == "search")
        self.assertFalse(self.window.search_view.entry.get_delegate().is_focus())
        sidebar.rows["search"].grab_focus()   # where a click leaves it
        sidebar.rows["search"].activate()
        keyboard.type_text("word")
        wait_for(lambda: self.window.search_view.entry.get_text() == "word")
        # An app's page left open above the search page stays, its keys its own.
        view = self.window.search_view
        view.navigation.push(self.Adw.NavigationPage(title="Zed", child=self.Gtk.Button(label="Install")))
        sidebar.rows["search"].grab_focus()
        sidebar.rows["search"].activate()
        self.assertIsNot(view.root_page, view.navigation.get_visible_page())
        self.assertFalse(view.entry.get_delegate().is_focus())

    def test_a_site_app_installs_from_flathub(self) -> None:
        calls: list = []
        with patch.object(self.window, "_start_install", lambda *args, **kwargs: calls.append((args, kwargs))):
            self.window._site_app_action(KRITA, "install")
        (apps, action, _after), kwargs = calls[0]
        self.assertEqual((["org.kde.krita"], "install", "flathub-install"),
                         ([app.id for app in apps], action, kwargs["helper_action"]))
        self.assertEqual("flatpak", apps[0].method)

    def _zed_row_buttons(self) -> list[str]:
        tiles = [tile for tile in self.widgets(self.window.search_view, self.AppTile)
                 if getattr(tile, "site", None) is ZED]
        self.assertEqual(1, len(tiles))
        return self.buttons(tiles[0]) + self.labels(tiles[0])

    def _install_zed(self):
        """Zed, which only Flathub has, starts installing from Find apps; the helper itself does not run."""

        self.api.apps["zed"] = [ZED]
        self.window.show_section("search")
        self.window.search_view.search("zed")
        wait_for(lambda: "Zed" in self.labels(self.window.search_view))
        with patch.object(self.window_module.InstallView, "start", lambda view: None):
            self.window._site_app_action(ZED, "install")
        return self.window.install_view

    def test_installing_from_find_apps_stays_on_find_apps(self) -> None:
        from caramos_app_center.ui.search import job_app_id

        self._install_zed()
        self.assertEqual("search", self.window.section)
        self.assertEqual((job_app_id(self.window.catalog, ZED),), self.window.jobs.state.app_ids)
        self.assertEqual("install", self.window.jobs.state.action)
        self.assertIn("Installing…", self._zed_row_buttons())
        self.assertNotIn("Install", self._zed_row_buttons())
        # The install page is still the one of Suggestions, with its own progress.
        self.assertEqual("install", self.window.stack.get_visible_child_name())
        self.window.install_view._on_event({"event": "progress", "id": "org.example.Zed", "percent": 50})
        self.assertEqual(50, self.window.jobs.state.percent)
        self.assertIn("Installing… 50%", self._zed_row_buttons())

    def test_a_catalog_app_installed_from_find_apps_shows_open_or_installed(self) -> None:
        self.api.apps["vlc"] = []
        self.window.show_section("search")
        view = self.window.search_view
        view.search("vlc")
        wait_for(lambda: "VLC" in self.labels(view))
        with patch.object(self.window_module.InstallView, "start", lambda v: None):
            self.window._store_action(CATALOG.app("vlc"), "install")
        self.assertEqual("search", self.window.section)
        self.assertIn("Installing…", self.labels(view))
        with patch.object(self.window_module, "installed_apps", lambda catalog: {"vlc"}):
            self.window.install_view._on_event({"event": "done", "id": "vlc", "ok": True})
            self.window.install_view._on_exit(0, False)
            wait_for(lambda: "Installed" in self.labels(view))
        self.assertNotIn("Install", self.buttons(view))
        self.assertFalse([t for t in self.labels(view) if t.startswith("Installing")])

    def test_cancelled_install_from_find_apps_puts_install_back(self) -> None:
        view = self._install_zed()
        view._on_exit(126, True)
        self.assertFalse(self.window.jobs.busy)
        self.assertEqual("search", self.window.section)
        wait_for(lambda: "Install" in self._zed_row_buttons())   # nothing changed: the tile drops the job's progress

    def test_job_end_while_hidden_restores_rows(self) -> None:
        view = self._install_zed()
        self.window.present()
        wait_for(self.window.get_mapped)
        self.window.close()   # the job goes on in the background
        self.assertFalse(self.window.get_visible())
        self.assertTrue(self.window.hidden_job)
        with patch.object(self.window_module.MainWindow, "_finish_hidden_job", lambda win: False):
            view._on_event({"event": "done", "id": "org.example.Zed", "ok": True})
            view._on_exit(0, False)
        self.window.present()
        wait_for(self.window.get_mapped)
        wait_for(lambda: not [t for t in self._zed_row_buttons() if t.startswith("Installing")])
        texts = self._zed_row_buttons()
        self.assertFalse([text for text in texts if text.startswith("Installing")])
        self.assertTrue("Install" in texts or "Installed" in texts)

    def test_a_flathub_install_from_find_apps_does_not_show_install_after_it(self) -> None:
        """Reading the Flatpak list takes a while on a weak PC: until it is read, the tile keeps the job's end, not
        Install."""

        view = self._install_zed()
        wait_for(lambda: self.window.flatpaks == {"org.kde.krita"})   # the list read when Find apps opened
        reading, read = threading.Event(), threading.Event()

        def flatpaks() -> set[str]:
            reading.set()
            read.wait(10)
            return {"org.example.Zed"}

        with patch.object(self.window_module, "installed_flatpaks", flatpaks):
            view._on_event({"event": "done", "id": "org.example.Zed", "ok": True})
            view._on_exit(0, False)
            wait_for(reading.is_set)
            settle(0.2)
            meanwhile = self._zed_row_buttons()
            read.set()
            wait_for(lambda: "Installed" in self._zed_row_buttons())
        self.assertNotIn("Install", meanwhile)
        self.assertFalse([text for text in self._zed_row_buttons() if text.startswith("Installing")])

    def test_find_apps_opened_while_the_lists_are_read_after_a_job_does_not_show_install(self) -> None:
        """Find apps opened a moment after a job ends reads the Flatpak list again, and that read can end first. Until
        the window has read the catalog's list too, the job's app keeps the job's end, not Install."""

        self.api.apps["vlc"] = []
        self.window.show_section("search")
        view = self.window.search_view
        view.search("vlc")
        wait_for(lambda: "VLC" in self.labels(view))
        wait_for(lambda: self.window.flatpaks == {"org.kde.krita"})   # the list read when Find apps opened
        with patch.object(self.window_module.InstallView, "start", lambda v: None):
            self.window._store_action(CATALOG.app("vlc"), "install")
        self.window.show_section("installed")   # the person looks elsewhere while it installs
        reading, read = threading.Event(), threading.Event()

        def installed(catalog) -> set[str]:
            reading.set()
            read.wait(10)
            return {"vlc"}

        flatpaks = {"org.kde.krita", "org.example.Read"}
        with patch.object(self.window_module, "installed_apps", installed), \
                patch.object(self.window_module, "installed_flatpaks", lambda: set(flatpaks)):
            self.window.install_view._on_event({"event": "done", "id": "vlc", "ok": True})
            self.window.install_view._on_exit(0, False)
            wait_for(reading.is_set)
            self.window.show_section("search")
            wait_for(lambda: self.window.flatpaks == flatpaks)   # Find apps' own read of the list ended
            meanwhile = self.buttons(view) + self.labels(view)
            read.set()
            wait_for(lambda: "Installed" in self.labels(view))
        self.assertNotIn("Install", meanwhile)
        self.assertFalse([text for text in self.labels(view) if text.startswith("Installing")])

    def test_the_job_bar_of_an_install_from_find_apps_opens_the_install_page(self) -> None:
        """The install page of Suggestions shows how each app goes: the job bar opens it, wherever the install
        started and wherever the person went meanwhile."""

        self.window._on_detected(set())
        self._install_zed()
        self.window.show_section("installed")
        self.window.sidebar.job_button.emit("clicked")
        self.assertEqual("suggest", self.window.section)
        self.assertEqual("install", self.window.stack.get_visible_child_name())

    def test_the_picker_leaves_an_app_page_of_find_apps_for_the_search(self) -> None:
        """An install keeps Find apps on the app's page. A key typed on the picker, or its "Find other apps" link,
        shows the search page again, with the cursor in the box."""

        from gi.repository import Gdk

        self.window._on_detected(set())
        self.window.show_section("search")
        view = self.window.search_view
        wait_for(lambda: "Krita" in self.labels(view))
        for leave in (lambda: self.press(Gdk.KEY_v), self.window.wizard.on_find):
            view.open_app(KRITA)
            wait_for(lambda: "Links" in self.labels(view.navigation.get_visible_page()))
            self.window.show_section("suggest")
            leave()
            self.assertEqual("search", self.window.section)
            self.assertIs(view.root_page, view.navigation.get_visible_page())
            wait_for(view.entry.get_delegate().is_focus)
        wait_for(lambda: ("search", "v", "", 1) in self.api.calls)

    def test_building_the_api_runs_no_program(self) -> None:
        """The window builds the API in the main loop: the version its requests carry (dpkg-query) is asked by the
        first request, in the API's pool."""

        with patch.object(self.window_module.MainWindow, "_apps_api", self._original_apps_api), \
                patch("subprocess.Popen", side_effect=AssertionError("a program ran in the main loop")) as popen:
            api = self.window._apps_api()
        self.addCleanup(api.pool.shutdown, wait=True)
        popen.assert_not_called()

    def test_a_site_app_the_catalog_has_uses_the_catalogs_flow(self) -> None:
        telegram = site_app("tg", "Telegram", flatpak_id="org.telegram.desktop")
        calls: list = []
        with patch.object(self.window, "_store_action", lambda app, action: calls.append((app.id, action))):
            self.window._site_app_action(telegram, "install")
        self.assertEqual([("telegram", "install")], calls)

    def test_a_site_app_without_a_flathub_id_that_the_catalog_has_uses_the_catalogs_flow(self) -> None:
        chitup = site_app("chitup-office", "CHITUP OFFICE", category_slug="office")
        calls: list = []
        with patch.object(self.window, "_store_action", lambda app, action: calls.append((app.id, action))), \
                patch.object(self.window, "_start_install", lambda *args, **kwargs: calls.append("flathub")):
            self.window._site_app_action(chitup, "install")
        self.assertEqual([("chitup-office", "install")], calls)

    def test_open_never_launches_a_flathub_launcher_for_a_catalog_app(self) -> None:
        chrome = site_app("chrome", "Chrome", flatpak_id="com.google.Chrome")
        launched: list[str] = []
        with patch.object(self.window, "_launch", lambda desktop_id, subject=None: launched.append(desktop_id)):
            self.window._site_app_action(chrome, "open")
        self.assertEqual([], launched)

    def test_search_header_has_one_back_button_only_when_the_window_is_folded(self) -> None:
        # libadwaita puts the window's back-to-sidebar button on the root page of the section's own NavigationView.
        self.window.show_section("search")
        header = self.widgets(self.window.search_view.root_page, self.Adw.HeaderBar)[0]

        def backs():
            return [b for b in self.widgets(header, self.Gtk.Button)
                    if b.get_icon_name() == "go-previous-symbolic" and b.get_mapped()]

        self.window.set_default_size(1080, 760)
        self.window.present()
        settle(0.5)
        self.assertFalse(self.window.split.get_collapsed())
        self.assertEqual([], backs())
        self.window.set_default_size(600, 720)
        settle(0.8)
        self.assertTrue(self.window.split.get_collapsed())
        self.assertEqual(1, len(backs()))
        backs()[0].emit("clicked")
        self.assertFalse(self.window.split.get_show_content())

    def test_open_launches_the_flatpak(self) -> None:
        launched: list[str] = []
        with patch.object(self.window, "_launch", lambda desktop_id, subject=None: launched.append(desktop_id)):
            self.window._site_app_action(KRITA, "open")
        self.assertEqual(["org.kde.krita.desktop"], launched)

    def test_the_api_caches_in_the_api_folder_of_the_app_centers_cache(self) -> None:
        with patch.object(self.window_module.MainWindow, "_apps_api", self._original_apps_api):
            api = self.window._apps_api()
        self.assertEqual("caramos-app-center/api", "/".join(api.cache.directory.parts[-2:]))


@NEEDS_DISPLAY
class PictureSizeTests(GtkCase):
    """Final review F11: an icon or a screenshot of the apps site wider or taller than 4096 pixels is never decoded."""

    def test_a_picture_above_the_limit_is_refused(self) -> None:
        from caramos_app_center.ui import common, site_detail

        self.assertEqual(4096, common.MAX_PICTURE_SIDE)
        for width, height in ((4097, 2), (2, 4097)):
            self.assertIsNone(site_detail.shrink(png_bytes(width, height)), (width, height))
        self.assertIsNotNone(site_detail.shrink(png_bytes(4096, 2)))
        self.assertIsNone(site_detail.shrink(b"not a picture"))
        with tempfile.TemporaryDirectory() as folder:
            big, small = Path(folder) / "big", Path(folder) / "small"
            big.write_bytes(png_bytes(2, 4097))
            small.write_bytes(png_bytes(64, 64))
            image = self.Gtk.Image()
            self.assertFalse(common.set_icon_file(image, big))
            self.assertIsNone(image.get_paintable())   # the placeholder stays
            self.assertTrue(common.set_icon_file(image, small))
            self.assertIsNotNone(image.get_paintable())

    def test_the_size_comes_from_the_header_before_anything_decodes(self) -> None:
        from gi.repository import Gdk, GdkPixbuf

        from caramos_app_center.ui import common, site_detail

        asked = []

        def info(path):   # a small PNG whose header would say 5000 pixels wide
            asked.append(path)
            return "png", 5000, 10

        def never(*_args):
            raise AssertionError("decoded")

        with tempfile.TemporaryDirectory() as folder:
            icon = Path(folder) / "icon"
            icon.write_bytes(png_bytes())
            with patch.object(GdkPixbuf.Pixbuf, "get_file_info", info), \
                    patch.object(GdkPixbuf, "PixbufLoader", never), \
                    patch.object(Gdk.Texture, "new_from_filename", never):
                self.assertIsNone(site_detail.shrink(png_bytes()))
                self.assertFalse(common.set_icon_file(self.Gtk.Image(), icon))
        self.assertEqual(2, len(asked))
        self.assertTrue(asked[0].startswith("/proc/self/fd/"))   # the screenshot, from memory
        self.assertEqual(str(icon), asked[1])


class ScreenshotApiTests(unittest.TestCase):
    """AppsApi.screenshot: bytes in memory only."""

    def test_screenshot_is_fetched_from_allowed_hosts_and_never_cached(self) -> None:
        import io
        import urllib.parse

        requests = []

        class Response(io.BytesIO):
            def __enter__(self):
                return self

            def __exit__(self, *exc):
                self.close()

        def opener(request, timeout=None):
            requests.append(request)
            return Response(b"PNGDATA")

        with tempfile.TemporaryDirectory() as tmp:
            cache = apps_api.ApiCache(Path(tmp))
            api = apps_api.AppsApi(cache, lang="vi", opener=opener, version="1.0.0")
            self.assertEqual(b"PNGDATA", api.screenshot("https://dl.flathub.org/s.png"))
            self.assertEqual([], list(Path(tmp).iterdir()))
            self.assertEqual("GET", requests[0].get_method())
            self.assertEqual("CaramOS-App-Center/1.0.0", requests[0].get_header("User-agent"))
            self.assertIsNone(api.screenshot("https://evil.example/s.png"))
            self.assertIsNone(api.screenshot("http://dl.flathub.org/s.png"))
            self.assertEqual(1, len(requests))
            self.assertEqual("dl.flathub.org", urllib.parse.urlsplit(requests[0].full_url).hostname)

    def test_screenshot_failure_is_none(self) -> None:
        import urllib.error

        def opener(request, timeout=None):
            raise urllib.error.URLError("down")

        with tempfile.TemporaryDirectory() as tmp:
            api = apps_api.AppsApi(apps_api.ApiCache(Path(tmp)), lang="vi", opener=opener, version="1")
            self.assertIsNone(api.screenshot("https://dl.flathub.org/s.png"))


if __name__ == "__main__":
    unittest.main()
