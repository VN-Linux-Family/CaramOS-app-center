"""The window's frame: the sidebar of four sections, each built when first opened, the job bar and the update count,
closing while a job runs, and the background scan (ui/window.py, ui/shell.py, ui/inventory_store.py). GTK tests skip
without a display; the scan store needs only GLib. Tests run without a .mo file, so they assert the English msgids."""

from __future__ import annotations

import os
import subprocess
import sys
import tempfile
import time
import unittest
from types import SimpleNamespace
from dataclasses import replace
from pathlib import Path
from unittest.mock import Mock, patch

import display_lock  # noqa: F401 - one test run at a time on this X server (display_lock.py)
from caramos_app_center import updates
from caramos_app_center.catalog import load_catalog

ROOT = Path(__file__).parents[1]
DIST = ROOT / "usr/lib/python3/dist-packages"
DATA = ROOT / "usr/share/caramos-app-center"
CATALOG = load_catalog(DATA / "catalog.json", DATA / "recipes")
FIXTURE = ROOT / "tests/data/inventory/cinnamon/scan.json"
WAITING = "Waiting for another program that is installing updates to finish…"


def _glib():
    try:
        import gi

        gi.require_version("GLib", "2.0")
        gi.require_version("Gio", "2.0")
        from gi.repository import Gio, GLib
    except (ImportError, ValueError):
        return None
    return GLib, Gio


def settle(seconds: float = 0.2) -> None:
    from gi.repository import GLib

    context = GLib.MainContext.default()
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if not context.iteration(False):
            time.sleep(0.01)


def wait_for(condition, seconds: float = 20.0) -> None:
    from gi.repository import GLib

    context = GLib.MainContext.default()
    deadline = time.monotonic() + seconds
    while not condition():
        if time.monotonic() > deadline:
            raise AssertionError("timed out")
        # Sleep only when nothing was waiting: reading a scan's output takes one main loop turn per chunk.
        if not context.iteration(False):
            time.sleep(0.01)


def fixture_command(calls: list | None = None):
    """The scan child with the Cinnamon fixture (no scan of this computer)."""

    def command(*, ram: bool, updates: str) -> list[str]:
        if calls is not None:
            calls.append((ram, updates))
        return [sys.executable, "-m", "caramos_app_center.inventory", "--fixture", str(FIXTURE)]

    return command


def _pids(path: Path) -> list[int]:
    try:
        return [int(word) for word in path.read_text().split()]
    except (OSError, ValueError):
        return []


def _alive(pid: int) -> bool:
    """Running and not a zombie."""

    try:
        state = Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()[0]
    except (OSError, IndexError):
        return False
    return state != "Z"


def _kill_sleep(pid: int) -> None:
    """Kill the test's `sleep 600` if it still runs (and the pid was not given to another program meanwhile)."""

    try:
        if Path(f"/proc/{pid}/cmdline").read_bytes().split(b"\0")[:2] == [b"sleep", b"600"]:
            os.kill(pid, 9)
    except OSError:
        pass


class FakeRun:
    def __init__(self, action, ids, on_event, on_exit) -> None:
        self.action, self.ids, self.on_event, self.on_exit = action, ids, on_event, on_exit


class Runs(list):
    def __call__(self, action, ids, on_event, on_exit) -> FakeRun:
        self.append(FakeRun(action, ids, on_event, on_exit))
        return self[-1]


class FakeApplication:
    def __init__(self) -> None:
        self.holds = self.releases = 0
        self.notifications: list = []

    def hold(self) -> None:
        self.holds += 1

    def release(self) -> None:
        self.releases += 1

    def send_notification(self, notification_id, notification) -> None:
        self.notifications.append((notification_id, notification))


@unittest.skipUnless(_glib(), "needs GLib")
class InventoryStoreTests(unittest.TestCase):
    def setUp(self) -> None:
        environ = patch.dict(os.environ, {"PYTHONPATH": str(DIST)})
        environ.start()
        self.addCleanup(environ.stop)

    def test_drop_updates_changes_the_count_and_the_entries_at_once(self) -> None:
        from caramos_app_center import inventory
        from caramos_app_center.ui.inventory_store import InventoryStore

        scanned, view, _recent = inventory.parse_scan_output(FIXTURE.read_text(encoding="utf-8"))
        store = InventoryStore()
        heard: list[int] = []
        store.subscribe(lambda: heard.append(1))
        store.drop_updates({"x"})   # nothing scanned yet
        self.assertEqual([], heard)
        store.inventory, store.updates = updates.with_updates(scanned, view), view
        first = view.apps[0][0].id
        before = updates.updates_count(view)
        store.drop_updates({first})
        self.assertEqual(before - 1, updates.updates_count(store.updates))
        self.assertIsNone(next(e for e in store.inventory.entries if e.id == first).update)
        self.assertEqual([1], heard)

    def test_an_update_that_ends_while_a_scan_runs_stays_off_the_count(self) -> None:
        from caramos_app_center import inventory
        from caramos_app_center.ui.inventory_store import InventoryStore

        scanned, view, _recent = inventory.parse_scan_output(FIXTURE.read_text(encoding="utf-8"))
        store = InventoryStore(fixture_command())
        store.inventory, store.updates = updates.with_updates(scanned, view), view
        first = view.apps[0][0].id
        before = updates.updates_count(view)
        store.load()   # reads the computer before the update ends: its answer still offers it
        store.drop_updates({first})
        self.assertEqual(before - 1, updates.updates_count(store.updates))
        wait_for(lambda: not store.loading)
        self.assertEqual("", store.error)
        self.assertEqual(before - 1, updates.updates_count(store.updates))
        self.assertIsNone(next(e for e in store.inventory.entries if e.id == first).update)
        store.load()   # a scan that starts after the update says what is left
        wait_for(lambda: not store.loading)
        self.assertEqual(before, updates.updates_count(store.updates))   # the fixture still offers it

    def test_loads_the_scan_and_runs_again_once_for_what_was_asked_meanwhile(self) -> None:
        from caramos_app_center.ui.inventory_store import InventoryStore

        calls: list = []
        store = InventoryStore(fixture_command(calls))
        heard: list[bool] = []
        store.subscribe(lambda: heard.append(store.loading))
        self.assertEqual((None, None, [], False, ""), (store.inventory, store.updates, store.history, store.loading,
                                                       store.error))
        store.load()
        self.assertTrue(store.loading)
        store.load(ram=True)
        store.load(updates="network")
        wait_for(lambda: not store.loading)
        # The two asks made while it was loading: one more run, with everything they asked for.
        self.assertEqual([(False, "local"), (True, "network")], calls)
        self.assertEqual(1188, len(store.inventory.entries))
        self.assertEqual(3, updates.updates_count(store.updates))
        self.assertEqual(2, len(store.history))
        self.assertEqual("", store.error)
        self.assertEqual([True, True, False], heard)

    def test_the_entries_carry_the_updates_of_the_scan(self) -> None:
        from caramos_app_center.ui.inventory_store import InventoryStore

        store = InventoryStore(fixture_command())
        store.load()
        wait_for(lambda: not store.loading)
        # Ruling R59: the Update buttons of Installed and of the app page, and the "Có bản mới" filter, read
        # entry.update; the store sets it from the scan's Updates page.
        offered = {entry.id: entry.update for entry in store.inventory.entries if entry.update is not None}
        self.assertEqual({entry.id: info for entry, info in store.updates.apps}, offered)
        self.assertEqual({"catalog:firefox", "deb:nginx"}, set(offered))

    def test_a_failed_scan_says_why_and_keeps_the_last_result(self) -> None:
        from caramos_app_center.ui.inventory_store import InventoryStore

        store = InventoryStore(fixture_command())
        store.load()
        wait_for(lambda: not store.loading)
        found = store.inventory
        for command, error in (([sys.executable, "-c", "import sys; sys.exit('the scan broke')"], "the scan broke"),
                               ([sys.executable, "-c", "print('[]')"], "not a scan"),
                               (["/nonexistent/caramos-scan"], "caramos-scan")):
            store.command = lambda *, ram, updates, command=command: command
            store.load()
            wait_for(lambda: not store.loading)
            self.assertIn(error, store.error)
            self.assertIs(found, store.inventory)
        store.command = fixture_command()
        store.load()
        wait_for(lambda: not store.loading)
        self.assertEqual("", store.error)

    def test_a_scan_that_hangs_is_stopped(self) -> None:
        from caramos_app_center.ui import inventory_store

        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        # What the scan prints, ready: the runs around the hung one end at once, well inside the short timeout.
        output = Path(folder.name) / "scan.json"
        output.write_text(subprocess.run(fixture_command()(ram=False, updates="local"), capture_output=True,
                                         text=True, check=True).stdout, encoding="utf-8")
        quick = lambda *, ram, updates: ["cat", str(output)]  # noqa: E731
        store = inventory_store.InventoryStore(quick)
        store.load()
        wait_for(lambda: not store.loading)
        found = store.inventory
        self.assertIsNotNone(found)
        heard: list[tuple[float, str, bool]] = []
        store.subscribe(lambda: heard.append((time.monotonic(), store.error, store.inventory is found)))
        pids = Path(folder.name) / "pids"
        self.addCleanup(lambda: [_kill_sleep(pid) for pid in _pids(pids)[1:]])
        # The scan hangs, with a program it started that keeps the scan's output open after the scan is gone; the
        # run after it is quick again.
        hung = iter([["sh", "-c", f"sleep 600 & echo $$ $! > {pids}; wait"]])
        store.command = lambda *, ram, updates: next(hung, None) or quick(ram=ram, updates=updates)
        with patch.object(inventory_store, "SCAN_TIMEOUT", 1):
            started = time.monotonic()
            store.load()
            store.load(updates="network")   # asked meanwhile: runs once the stopped scan is over
            wait_for(lambda: not store.loading)
        stopped = [(when, kept) for when, error, kept in heard if error == "the scan was stopped after 1 s"]
        self.assertEqual(1, len(stopped), heard)
        self.assertLess(stopped[0][0] - started, 5)
        self.assertTrue(stopped[0][1])           # the last result stays meanwhile
        self.assertEqual("", store.error)        # the run asked for meanwhile works
        self.assertEqual(3, len(heard))          # started, stopped (the next run starts), done
        wait_for(lambda: not _alive(_pids(pids)[0]))   # the scan itself was ended


@unittest.skipUnless(os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY"), "needs a display")
class WindowShellTests(unittest.TestCase):
    application = None

    @classmethod
    def setUpClass(cls) -> None:
        import gi

        gi.require_version("Gtk", "4.0")
        gi.require_version("Adw", "1")
        from gi.repository import Adw, Gio, GLib, Gtk

        if not Gtk.init_check():
            raise unittest.SkipTest("no display")
        Adw.init()
        cls.Adw, cls.GLib, cls.Gtk = Adw, GLib, Gtk
        # One application for the class: a second one with the same id cannot be exported on the bus.
        cls.application = Adw.Application(application_id=f"net.vietnamlinuxfamily.CaramOSAppCenterShell{os.getpid()}",
                                          flags=Gio.ApplicationFlags.NON_UNIQUE)
        cls.application.register(None)

    def setUp(self) -> None:
        from caramos_app_center.ui import window as window_module

        from caramos_app_center.ui.inventory_store import InventoryStore

        self.window_module = window_module
        home = tempfile.TemporaryDirectory()
        self.addCleanup(home.cleanup)
        # Opening Updates asks the store for a scan with the network: none starts here (it would scan this computer).
        self.scans: list[dict] = []
        self.real_load = InventoryStore.load
        for patcher in (patch.dict(os.environ, {"LANGUAGE": "en_US:en", "HOME": home.name, "PYTHONPATH": str(DIST)}),
                        patch.object(InventoryStore, "load",
                                     lambda store, *, ram=False, updates="local": self.scans.append(
                                         {"ram": ram, "updates": updates})),
                        patch.object(window_module.MainWindow, "_detect_installed", lambda self: None),
                        patch.object(window_module.MainWindow, "_apps_api", lambda self: Mock()),
                        patch.object(window_module.MainWindow, "_online", lambda self: True)):
            patcher.start()
            self.addCleanup(patcher.stop)
        self.home = Path(home.name)

    def window(self, **kwargs):
        kwargs.setdefault("first_run", False)
        window = self.window_module.MainWindow(self.application, CATALOG, **kwargs)
        self.addCleanup(window.destroy)
        return window

    def labels(self, widget) -> list[str]:
        found = []
        child = widget.get_first_child()
        while child is not None:
            if isinstance(child, self.Gtk.Label):
                found.append(child.get_label())
            found += self.labels(child)
            child = child.get_next_sibling()
        return found

    def find(self, widget, kind):
        if isinstance(widget, kind):
            return widget
        child = widget.get_first_child()
        while child is not None:
            found = self.find(child, kind)
            if found is not None:
                return found
            child = child.get_next_sibling()
        return None

    def test_window_opens_to_fit_the_monitor(self) -> None:
        with patch.object(self.window_module, "monitor_size", return_value=(1920, 1080)):
            self.assertEqual((1536, 918), self.window().get_default_size())
        with patch.object(self.window_module, "monitor_size", return_value=None):
            self.assertEqual((1080, 760), self.window().get_default_size())

    def test_window_has_its_sections_in_groups_and_opens_on_suggest(self) -> None:
        from caramos_app_center.ui.inventory_store import InventoryStore
        from caramos_app_center.ui.jobs import JobController

        from caramos_app_center.ui import app

        with patch.object(self.window_module, "monitor_size", return_value=None):
            window = self.window()
        # Owner 2026-12-11: more in the sidebar, "Starts at login" and the rest out of Installed's menu.
        self.assertEqual(("suggest", "search", "requests", "help", "installed", "updates", "history", "startup", "running",
                          "system", "cleanup", "lists"),
                         self.window_module.SECTIONS)
        self.assertEqual(self.window_module.SECTIONS, app.PAGES)   # --page reads them before GTK loads
        sidebar = window.sidebar
        self.assertEqual(list(self.window_module.SECTIONS), list(sidebar.rows))
        self.assertEqual(["Suggestions", "Find apps", "Ask for an app", "Help others find", "Installed", "Updates", "History",
                          "Startup apps", "Running now", "System parts", "Cleanup", "Back up apps"],
                         [self.labels(row)[0] for row in sidebar.rows.values()])
        # Between the two groups a line, no words.
        self.assertEqual([True], [isinstance(row.get_child(), self.Gtk.Separator) for row in sidebar.headings])
        self.assertEqual([], self.labels(sidebar.headings[0]))
        self.assertFalse(sidebar.headings[0].get_selectable())
        self.assertEqual("suggest", window.section)
        self.assertIs(sidebar.rows["suggest"], sidebar.listbox.get_selected_row())
        self.assertIs(window.stack, window.sections.get_visible_child())
        self.assertEqual("Suggestions", window.content.get_title())
        # The other sections are built when they are first opened.
        self.assertEqual(["suggest"], list(window.section_pages))
        self.assertIsInstance(window.jobs, JobController)
        self.assertIsInstance(window.inventory, InventoryStore)
        split = self.find(window, self.Adw.NavigationSplitView)
        self.assertEqual((220, 300, 0.3), (split.get_min_sidebar_width(), split.get_max_sidebar_width(),
                                           round(split.get_sidebar_width_fraction(), 2)))
        self.assertEqual((1080, 760), window.get_default_size())
        window._on_detected(set())
        self.assertEqual("wizard", window.stack.get_visible_child_name())

    def test_show_section_switches(self) -> None:
        window = self.window()
        window.inventory.load = lambda **kwargs: None   # opening Installed scans; not in this test
        window.show_section("installed")
        self.assertEqual("installed", window.section)
        page = window.sections.get_visible_child()
        self.assertIs(window.section_pages["installed"], page)
        self.assertIs(window.installed_view, page)
        self.assertIs(window.sidebar.rows["installed"], window.sidebar.listbox.get_selected_row())
        self.assertEqual("Installed", window.content.get_title())
        window.show_section("suggest")
        self.assertIs(window.stack, window.sections.get_visible_child())
        window.show_section("installed")
        self.assertIs(page, window.sections.get_visible_child())   # built once
        # Choosing a row of the sidebar opens its section.
        window.sidebar.listbox.select_row(window.sidebar.rows["updates"])
        self.assertEqual("updates", window.section)
        self.assertIs(window.updates_view, window.sections.get_visible_child())
        self.assertEqual("Updates", window.content.get_title())
        window.sidebar.rows["search"].activate()
        self.assertEqual("search", window.section)
        self.assertEqual(["suggest", "installed", "updates", "search"], list(window.section_pages))
        with self.assertRaises(ValueError):
            window.show_section("store")

    def test_the_sidebar_counts_the_requests_of_others(self) -> None:
        # Owner 2026-12-22: how many people need an app, next to its section. One static file, at most every 6 hours.
        from caramos_app_center.app_requests import AppRequest, Store, store_file
        from caramos_app_center.help_board import COUNT_FRESH, Board, HelpRequest

        config = tempfile.TemporaryDirectory()
        self.addCleanup(config.cleanup)
        env = patch.dict(os.environ, {"XDG_CONFIG_HOME": config.name})
        env.start()
        self.addCleanup(env.stop)
        ids = [char * 32 for char in "abc"]
        Store(store_file(), [AppRequest(id=ids[0], name="Lark")]).save()
        board = Mock()
        board.kept_board.return_value = Board(tuple(HelpRequest(id=i, name="App") for i in ids))
        board.board_is_fresh.return_value = True
        window = self.window()
        window._help_board = board
        self.assertFalse(window.sidebar.help_count.get_visible())
        window._count_help()
        self.assertEqual(("2", True), (window.sidebar.help_count.get_label(), window.sidebar.help_count.get_visible()))
        board.board_is_fresh.assert_called_once_with(COUNT_FRESH)
        board.read_board.assert_not_called()

    def test_ask_for_an_app_has_its_section_and_its_install_pages_go_back_to_it(self) -> None:
        from caramos_app_center.app_requests import AppRequest, Store

        config = tempfile.TemporaryDirectory()
        self.addCleanup(config.cleanup)
        env = patch.dict(os.environ, {"XDG_CONFIG_HOME": config.name})
        env.start()
        self.addCleanup(env.stop)
        Store(Store.load().path, [AppRequest(id="a" * 32, name="Lark", state="no_linux", seen=False)]).save()
        window = self.window()
        self.assertEqual("1", window.sidebar.request_count.get_label())   # an answer not seen yet
        self.assertTrue(window.sidebar.request_count.get_visible())
        window.ask_for_app("  lark  suite ")
        self.assertEqual("requests", window.section)
        self.assertEqual("lark suite", window.requests_view.name.get_text())
        self.assertFalse(window.sidebar.request_count.get_visible())   # seen
        window.link_back = "requests"
        window.show_section("installed")
        window._link_back_action()()
        self.assertEqual("requests", window.section)

    def test_app_lists_have_their_section_and_the_menu_opens_about(self) -> None:
        from caramos_app_center import problem

        window = self.window()
        self.assertTrue(window.lookup_action("export-list").get_enabled())
        self.assertTrue(window.lookup_action("import-list").get_enabled())
        window.show_section("lists")
        page = window.section_pages["lists"]
        buttons = {button.get_label(): button.get_action_name() for button in self.buttons(page)
                   if button.get_label()}
        # Signed out, the account part has only its Sign in button (test_account.py has the rest).
        self.assertEqual({"Save…": "win.export-list", "Open…": "win.import-list", "Sign in": None}, buttons)
        window.activate_action("win.about", None)
        dialog = window.get_visible_dialog()
        # Owner check 13/12: libadwaita's "Legal" and "Details" rows have no Vietnamese, so not Adw.AboutDialog; the
        # licence is said in the App Center's own words (round 2: it was missing).
        self.assertNotIsInstance(dialog, self.Adw.AboutDialog)
        labels = self.labels(dialog)
        self.assertIn("CaramOS App Center", labels)
        self.assertIn(f"Version {problem._version()}", labels)
        self.assertTrue(any("GNU General Public License, version 3 or later" in text for text in labels), labels)
        links = ("Read the licence", "Source code")
        self.assertEqual(list(links), [b.get_label() for b in self.buttons(dialog) if b.get_label() in links])
        dialog.force_close()

    def test_updates_looks_for_updates_with_the_network_the_first_time_it_opens(self) -> None:
        window = self.window()
        self.assertEqual([], self.scans)   # the sidebar's count is local until Updates opens (spec 7.11)
        window.show_section("updates")
        self.assertEqual([{"ram": False, "updates": "network"}], self.scans)
        window.show_section("installed")   # opening Installed scans with the memory in use, its own business
        window.show_section("updates")
        self.assertEqual(1, sum(scan["updates"] == "network" for scan in self.scans))   # once for this window

    def test_the_caramos_row_opens_the_update_center_or_says_it_cannot(self) -> None:
        window = self.window()
        window.show_section("updates")
        asked: list[str] = []
        with patch.object(self.window_module, "_desktop_app", lambda desktop_id: asked.append(desktop_id)):
            window.updates_view._on_open_tool("update-center")
        self.assertEqual(["caramos-update-center.desktop"], asked)   # not installed here: a toast, no traceback

    def test_an_answer_s_app_from_ubuntu_opens_rather_than_installing_flathub_s_copy(self) -> None:
        # Round 2 final pass: Flameshot answered as org.flameshot.Flameshot, Ubuntu's flameshot installed already.
        window = self.window()
        launched: list[str] = []
        shown = SimpleNamespace(should_show=lambda: True)
        with patch.object(self.window_module, "_desktop_app",
                          lambda desktop_id: shown if desktop_id == "org.flameshot.Flameshot.desktop" else None), \
                patch.object(window, "_launch", lambda launcher, *subject: launched.append(launcher)):
            opener = window._installed_opener("org.flameshot.Flameshot")
            self.assertIsNone(window._installed_opener("com.example.NotHere"))
            opener()
        self.assertEqual(["org.flameshot.Flameshot.desktop"], launched)

    class FakeMonitor:
        def __init__(self) -> None:
            self.handlers: list = []

        def connect(self, signal, handler) -> None:
            self.handlers.append((signal, handler))

    def offline_buttons(self, window) -> list[str]:
        window._show_offline()
        page = window.stack.get_child_by_name("offline")
        return [b.get_label() for b in self.buttons(page) if b.get_label()]

    def buttons(self, widget) -> list:
        found = [widget] if isinstance(widget, self.Gtk.Button) else []
        child = widget.get_first_child()
        while child is not None:
            found += self.buttons(child)
            child = child.get_next_sibling()
        return found

    def test_later_closes_only_the_first_run_window(self) -> None:
        self.assertEqual(["Later", "Try again"], self.offline_buttons(self.window(first_run=True)))
        self.assertEqual(["Try again"], self.offline_buttons(self.window(first_run=False)))

    def test_the_offline_page_connects_one_network_handler_however_often_it_shows(self) -> None:
        window = self.window()
        window.network = self.FakeMonitor()
        for _ in range(3):
            window._show_offline()
        self.assertEqual(1, len(window.network.handlers))
        self.assertEqual("network-changed", window.network.handlers[0][0])

    def fake_api(self):
        """A stand-in for the window's AppsApi that records what is asked of it (the real one would ask the network)."""

        from unittest.mock import Mock

        api = Mock()
        window_class = self.window_module.MainWindow
        patcher = patch.object(window_class, "_apps_api", lambda _window: api)
        patcher.start()
        self.addCleanup(patcher.stop)
        return api

    def test_the_window_asks_the_apps_site_nothing_before_find_apps_opens(self) -> None:
        """Owner 13/12: nothing is loaded ahead of time. The window used to download the site's app list (3 MB in
        memory) as soon as it showed, whatever section the person opened."""

        api = self.fake_api()
        window = self.window()
        window.network = self.FakeMonitor()
        window._on_map(window)
        settle()
        window._on_network_changed()
        settle()
        api.prefetch.assert_not_called()
        self.assertEqual([], [call for call in api.mock_calls if not call[0].startswith("pool")])

    def test_closing_the_window_shuts_down_the_api_pool_and_the_icon_loader(self) -> None:
        from concurrent.futures import ThreadPoolExecutor
        from unittest.mock import Mock

        from caramos_app_center.ui.icons import IconLoader

        api = Mock()
        api.pool = ThreadPoolExecutor(max_workers=1)
        self.addCleanup(api.pool.shutdown, wait=True)
        patcher = patch.object(self.window_module.MainWindow, "_apps_api", lambda _window: api)
        patcher.start()
        self.addCleanup(patcher.stop)
        window = self.window()
        window.show_section("search")
        self.assertIsInstance(window.icon_loader, IconLoader)
        self.assertFalse(window._on_close_request(window))   # closing for good, not hiding for a job
        with self.assertRaises(RuntimeError):
            api.pool.submit(int)
        with self.assertRaises(RuntimeError):
            window.icon_loader._pool.submit(int)

    def test_find_apps_uses_the_window_api(self) -> None:
        api = self.fake_api()
        window = self.window()
        window.show_section("search")
        self.assertIs(window.apps_api, window.search_view.api)
        self.assertIs(api, window.apps_api)

    def test_the_network_coming_back_leaves_the_offline_page_only_while_it_shows(self) -> None:
        window = self.window()
        shown: list[bool] = []
        window.show_wizard = lambda *args, **kwargs: shown.append(True)
        window._show_offline()
        window._on_network_changed()
        self.assertEqual([True], shown)
        window._set_page("done", self.Gtk.Label())
        window._on_network_changed()
        self.assertEqual([True], shown)

    def test_first_run_stays_on_suggest(self) -> None:
        window = self.window(page="installed", first_run=True)
        self.assertEqual("suggest", window.section)
        window._on_detected(set())
        self.assertEqual("suggest", window.section)
        self.assertEqual("wizard", window.stack.get_visible_child_name())
        self.assertEqual(["suggest"], list(window.section_pages))

    def test_a_page_opens_its_section_and_the_picker_waits_until_suggestions_open(self) -> None:
        window = self.window(page="updates")
        self.assertEqual("updates", window.section)
        self.assertEqual(["updates"], list(window.section_pages))
        window._on_detected(set())
        self.assertIsNone(window.wizard)
        window.show_section("suggest")
        self.assertEqual("wizard", window.stack.get_visible_child_name())
        self.assertIsNotNone(window.wizard)

    def test_links_open_in_find_apps_and_windows_files_in_suggestions(self) -> None:
        # Owner check 13/12: a link's page is an app's page of Find apps (title, Back, the sidebar on Find apps).
        window = self.window(page="installed")
        window._on_detected(set())
        window.open_link("caramos-app://install/vlc")
        self.assertEqual("search", window.section)
        self.assertIn("VLC", self.labels(window.search_view.navigation.get_visible_page()))
        window.show_section("updates")
        with patch.object(self.window_module.threading, "Thread"):
            window.open_windows_file("/tmp/setup.exe")
        self.assertEqual("suggest", window.section)
        self.assertEqual("windows", window.stack.get_visible_child_name())

    def test_installing_from_the_picker_takes_the_helper(self) -> None:
        window = self.window()
        window._on_detected(set())
        starts = []
        with patch.object(self.window_module.InstallView, "start", lambda view: starts.append(view)):
            window.show_section("installed")
            window._install_from_wizard(["vlc"])
        self.assertEqual("suggest", window.section)
        self.assertEqual("install", window.stack.get_visible_child_name())
        self.assertTrue(window.jobs.busy)
        self.assertEqual("Installing VLC", window.jobs.state.title)
        self.assertTrue(window.sidebar.job_button.get_visible())
        # While it runs, another install waits.
        toasts = []
        window.toasts.add_toast = lambda toast: toasts.append(toast.get_title())
        with patch.object(self.window_module.InstallView, "start", lambda view: starts.append(view)):
            window._install_from_wizard(["firefox"])
        self.assertEqual(1, len(starts))
        self.assertEqual(["Wait until the current job is done"], toasts)
        # Nor is a removal asked about (the picker would remember it as removed).
        removed = []
        window._confirm_remove(CATALOG.app("firefox"), lambda: removed.append(True))
        self.assertIsNone(window.get_visible_dialog())
        self.assertEqual([], removed)
        self.assertEqual(2, len(toasts))
        view = starts[0]
        view.run = object()   # running, as the helper would be
        with patch.object(self.window_module.MainWindow, "_detect_after", lambda self, results, after: None):
            view._on_exit(0, False)
        self.assertFalse(window.jobs.busy)
        self.assertFalse(window.sidebar.job_button.get_visible())

    def test_a_double_click_on_remove_asks_once(self) -> None:
        # Round 2 (13/12): two clicks on Remove opened two questions, one over the other.
        window = self.window()
        removed, presented = [], []
        real_present = self.Adw.Dialog.present
        with patch.object(self.Adw.Dialog, "present", lambda dialog, parent: (presented.append(dialog),
                                                                             real_present(dialog, parent))):
            window._confirm_remove(CATALOG.app("firefox"), lambda: removed.append(True))
            window._confirm_remove(CATALOG.app("firefox"), lambda: removed.append(True))
            self.assertEqual(1, len(presented))
            presented[0].emit("response", "cancel")   # answered: Remove asks again
            window._confirm_remove(CATALOG.app("firefox"), lambda: removed.append(True))
        self.assertEqual(2, len(presented))
        for dialog in presented:
            dialog.force_close()
        self.assertEqual([], removed)

    def detect_after(self, window, results) -> list:
        """_detect_after with the installed state read as nothing; the results `after` was given."""

        seen: list = []
        with patch.object(self.window_module, "installed_apps", lambda catalog: set()), \
                patch.object(self.window_module, "installed_flatpaks", lambda: set()):
            window._detect_after(results, seen.append)
            wait_for(lambda: seen)
        return seen

    def test_an_install_rescans_the_computer(self) -> None:
        window = self.window()
        window.scan_started = True
        self.detect_after(window, {"vlc": (True, "")})
        self.assertEqual([{"ram": False, "updates": "local"}], self.scans)

    def test_an_install_does_not_rescan_before_the_first_scan_or_after_a_cancel(self) -> None:
        window = self.window()
        self.detect_after(window, {"vlc": (True, "")})   # no scan started yet
        window.scan_started = True
        self.detect_after(window, None)   # authentication cancelled
        self.assertEqual([], self.scans)

    def test_a_finished_install_refreshes_find_apps(self) -> None:
        from unittest.mock import Mock

        window = self.window()
        window.search_view = Mock()
        self.detect_after(window, {"vlc": (True, "")})
        window.search_view.refresh_installed.assert_called_once_with()

    def test_install_view_reports_overall_percent(self) -> None:
        reported: list[int] = []
        view = self.window_module.InstallView([CATALOG.app("vlc"), CATALOG.app("firefox")], action="install",
                                              on_done=lambda results: None, on_cancelled=lambda: None,
                                              on_progress=reported.append)
        view._on_event({"event": "start", "id": "vlc", "index": 1, "total": 2})
        view._on_event({"event": "progress", "id": "vlc", "percent": 50})
        view._on_event({"event": "done", "id": "vlc", "ok": True})
        view._on_event({"event": "progress", "id": "firefox", "percent": 50})
        view._on_event({"event": "done", "id": "firefox", "ok": False, "error": "no space"})
        self.assertEqual([0, 25, 50, 75, 100], reported)

    def test_the_menu_button_has_no_tooltip_while_its_menu_is_open(self) -> None:
        # Owner check 13/12 (round 1): "Menu" showed over About, as the account button's over Sign out (#77).
        sidebar = self.window().sidebar
        menu, = [w for w in self.descendants(sidebar) if isinstance(w, self.Gtk.MenuButton)]
        self.assertEqual("Menu", menu.get_tooltip_text())
        menu.set_active(True)
        self.assertIsNone(menu.get_tooltip_text())
        menu.set_active(False)
        self.assertEqual("Menu", menu.get_tooltip_text())

    def descendants(self, widget) -> list:
        found = [widget]
        child = widget.get_first_child()
        while child is not None:
            found += self.descendants(child)
            child = child.get_next_sibling()
        return found

    def test_sidebar_job_bar_and_update_count(self) -> None:
        from caramos_app_center.ui.jobs import JobState

        sidebar = self.window().sidebar
        self.assertFalse(sidebar.job_button.get_visible())
        self.assertFalse(sidebar.count.get_visible())
        state = JobState("Updating Zalo", 60, "", ("catalog:zalo-full",), 1, 1)
        sidebar.set_job(state)
        self.assertTrue(sidebar.job_button.get_visible())
        self.assertEqual(["Updating Zalo", "60%"], [text for text in self.labels(sidebar.job_button)
                                                     if text and text != WAITING])
        self.assertAlmostEqual(0.6, sidebar.job_bar.get_fraction())
        self.assertFalse(sidebar.job_message.get_visible())
        sidebar.set_job(replace(state, message=WAITING))
        self.assertTrue(sidebar.job_message.get_visible())
        self.assertEqual(WAITING, sidebar.job_message.get_label())
        # The picker's own install page shows its progress: the sidebar only says it is working.
        sidebar.set_job(JobState("Installing 3 apps", 0, "", (), 0, 0))
        self.assertTrue(sidebar.job_spinner.get_visible())
        self.assertFalse(sidebar.job_bar.get_visible())
        sidebar.set_job(replace(state, quiet=True))
        self.assertFalse(sidebar.job_button.get_visible())
        sidebar.set_job(state)
        sidebar.set_job(None)
        self.assertFalse(sidebar.job_button.get_visible())
        sidebar.set_update_count(3)
        self.assertTrue(sidebar.count.get_visible())
        self.assertEqual("3", sidebar.count.get_label())
        sidebar.set_update_count(0)
        self.assertFalse(sidebar.count.get_visible())

    def test_a_two_line_message_stays_inside_the_window(self) -> None:
        from caramos_app_center.ui.jobs import JobState

        window = self.window()
        window.scan_started = True   # no scan of this computer
        window.present()
        message = window.sidebar.job_message
        window.sidebar.set_job(JobState("Updating Zalo", 60, WAITING, (), 1, 1))

        def bounds():
            ok, rect = message.compute_bounds(window)
            return rect if ok and rect.get_height() > 0 else None

        wait_for(lambda: bounds() is not None)
        wait_for(lambda: message.get_height() > 20)   # the message takes two lines
        rect = bounds()
        self.assertLessEqual(rect.get_y() + rect.get_height(), window.get_height())

    def test_clicking_the_job_bar_opens_the_section_the_job_belongs_to(self) -> None:
        window = self.window()
        runs = Runs()
        window.jobs.run_factory = runs
        window.show_section("updates")
        window.jobs.start([("apt-refresh", [])], title="Checking for updates", entry_ids=(), on_done=lambda r: None)
        self.assertTrue(window.sidebar.job_button.get_visible())
        window.show_section("suggest")
        window.sidebar.job_button.emit("clicked")
        self.assertEqual("updates", window.section)
        runs[0].on_exit(0, False)
        self.assertFalse(window.sidebar.job_button.get_visible())

    def test_closing_while_a_job_runs_hides_the_window_and_reports_when_done(self) -> None:
        window = self.window()
        runs = Runs()
        window.jobs.run_factory = runs
        application = FakeApplication()
        closed = []
        window.get_application = lambda: application
        window.close = lambda: closed.append(True)
        done = []
        window.jobs.start([("pkg-upgrade", ["nginx"])], title="Updating nginx", entry_ids=("deb:nginx",),
                          on_done=done.append)
        self.assertTrue(window.emit("close-request"))
        self.assertEqual((1, 0), (application.holds, application.releases))
        self.assertEqual([], closed)
        runs[0].on_event({"event": "done", "id": "nginx", "ok": True})
        runs[0].on_exit(0, False)
        wait_for(lambda: closed)
        self.assertEqual(1, len(done))   # the job's own end ran first
        self.assertEqual(1, len(application.notifications))
        self.assertEqual((1, 1), (application.holds, application.releases))
        # Closed now: nothing runs, so the window closes for good.
        self.assertFalse(window.emit("close-request"))

    def test_a_job_started_when_the_hidden_one_ends_keeps_the_window_hidden(self) -> None:
        window = self.window()
        runs = Runs()
        window.jobs.run_factory = runs
        application = FakeApplication()
        closed = []
        window.get_application = lambda: application
        window.close = lambda: closed.append(True)

        def follow_up(_result) -> None:
            window.jobs.start([("pkg-upgrade", ["nginx-common"])], title="Updating nginx-common", entry_ids=(),
                              on_done=lambda _result: None)

        window.jobs.start([("pkg-upgrade", ["nginx"])], title="Updating nginx", entry_ids=("deb:nginx",),
                          on_done=follow_up)
        self.assertTrue(window.emit("close-request"))
        runs[0].on_exit(0, False)
        context = self.GLib.MainContext.default()
        for _ in range(50):
            context.iteration(False)
        # The window stays hidden and quiet while the job its first one started runs.
        self.assertTrue(window.jobs.busy)
        self.assertEqual(([], []), (closed, application.notifications))
        runs[1].on_exit(0, False)
        wait_for(lambda: closed)
        self.assertEqual(1, len(application.notifications))
        self.assertEqual((1, 1), (application.holds, application.releases))

    def test_the_scan_starts_two_seconds_after_the_window_shows(self) -> None:
        window = self.window()
        timers = []
        with patch.object(self.window_module.GLib, "timeout_add_seconds",
                          lambda seconds, callback: timers.append((seconds, callback)) or 1):
            window._on_map(window)
            window._on_map(window)   # shown again: no second scan
        self.assertEqual([2], [seconds for seconds, _callback in timers])
        loads = []
        window.inventory.load = lambda **kwargs: loads.append(kwargs)
        window._count_help = lambda: loads.append("others")   # the number of requests of others, after the scan
        self.assertFalse(timers[0][1]())
        self.assertEqual([{}, "others"], loads)

    def test_the_update_count_comes_from_the_scan(self) -> None:
        window = self.window()
        window.inventory.command = fixture_command()
        self.real_load(window.inventory)
        wait_for(lambda: not window.inventory.loading)
        self.assertEqual("3", window.sidebar.count.get_label())
        self.assertTrue(window.sidebar.count.get_visible())


if __name__ == "__main__":
    unittest.main()
