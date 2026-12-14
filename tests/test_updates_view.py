"""The Updates page (ui/updates.py): the rows, Update all, the System parts page, Check again and what a failed update
shows, over a fake store and a job controller with fake helper runs. GTK tests skip without a display. Tests run without
a .mo file, so they assert the English msgids."""

from __future__ import annotations

import time
import unittest
from dataclasses import replace
from datetime import date, datetime, timedelta
from unittest.mock import patch

import display_lock  # noqa: F401 - one test run at a time on this X server (display_lock.py)
from caramos_app_center import updates
from caramos_app_center.history import DayGroup
from caramos_app_center.model import Entry, Kind, Origin, Tab, UpdateInfo
from test_search_view import NEEDS_DISPLAY, GtkCase, settle, wait_for

# A computer with caramos-ota older than 1.5.4.9 (no background system updates), whatever the test machine has; the
# tests of those updates set their own (system_updates.py).
_UNIT_DIRS = patch("caramos_app_center.system_updates.UNIT_DIRS", ())


def setUpModule() -> None:
    _UNIT_DIRS.start()


def tearDownModule() -> None:
    _UNIT_DIRS.stop()


class FakeRun:
    def __init__(self, action, ids, on_event, on_exit) -> None:
        self.action, self.ids, self.on_event, self.on_exit = action, ids, on_event, on_exit


class Runs(list):
    def __call__(self, action, ids, on_event, on_exit) -> FakeRun:
        self.append(FakeRun(action, ids, on_event, on_exit))
        return self[-1]


def entry(entry_id: str, name: str, packages=(), **fields) -> Entry:
    return Entry(id=entry_id, name=name, kind=Kind.APP, tab=Tab.YOURS, section="windows", origin=Origin.DISTRO,
                 packages=tuple(packages), **fields)


ZALO = entry("catalog:zalo-full", "Zalo", appimage="/opt/zalo/Zalo.AppImage")
FIREFOX = entry("deb:firefox", "Firefox", ["firefox", "firefox-locale-vi"])
KRITA = entry("flatpak:org.kde.krita", "Krita", flatpak_id="org.kde.krita", flatpak_installation="system")
GIMP = entry("flatpak:org.gimp.GIMP", "GIMP", flatpak_id="org.gimp.GIMP", flatpak_installation="user")
ROWS = [(ZALO, UpdateInfo("26.10.11", "26.11.20", 0, "zalo")),
        (FIREFOX, UpdateInfo("146.0", "147.0", 71_000_000, "apt", ("firefox", "firefox-locale-vi"))),
        (KRITA, UpdateInfo("5.2", "5.3", 0, "flatpak")),
        (GIMP, UpdateInfo("2.10", "3.0", 0, "flatpak"))]
SYSTEM = [("libc6", "2.39-1", "2.39-2"), ("libcurl4t64", "8.5-1", "8.5-2")]


def make_view(*, apps=ROWS, system=SYSTEM, excluded=(), caramos=True, age=2.0) -> updates.UpdatesView:
    return updates.UpdatesView(list(apps), list(system), 310 * 1024**2, list(excluded), caramos,
                               datetime.now().replace(hour=9, minute=12, second=0).isoformat(timespec="seconds"), age)


class FakeStore:
    def __init__(self, view=None, history=None) -> None:
        self.updates = view if view is not None else make_view()
        self.history = history if history is not None else [DayGroup(date.today(), ["Zalo 26.11.20"], 42),
                                                           DayGroup(date.today() - timedelta(days=1),
                                                                    ["Google Chrome 132.0"], 0)]
        self.inventory = None
        self.loading = False
        self.error = ""
        self.loads: list[dict] = []
        self.subscribers: list = []
        self.dropped: list = []

    def subscribe(self, callback) -> None:
        self.subscribers.append(callback)

    def load(self, *, ram: bool = False, updates: str = "local") -> None:
        self.loads.append({"ram": ram, "updates": updates})

    def drop_updates(self, entry_ids, *, system: bool = False) -> None:
        self.dropped.append((set(entry_ids), system))
        self.updates = updates.without_updated(self.updates, entry_ids, system=system)
        self.change()

    def change(self) -> None:
        for callback in self.subscribers:
            callback()


@NEEDS_DISPLAY
class UpdatesPageTests(GtkCase):
    def page(self, store: FakeStore | None = None, **kwargs):
        from caramos_app_center.ui.jobs import JobController
        from caramos_app_center.ui.updates import UpdatesPage

        self.store = store or FakeStore()
        self.runs = Runs()
        self.jobs = JobController(lambda state: self.page_view.on_job_change(), run_factory=self.runs)
        self.opened: list[str] = []
        self.failures: list = []
        self.changed = 0
        self.page_view = UpdatesPage(self.store, self.jobs, on_open_tool=self.opened.append,
                                     on_failure=lambda *args: self.failures.append(args),
                                     on_changed=lambda: setattr(self, "changed", self.changed + 1), **kwargs)
        window = self.Gtk.Window()
        window.set_child(self.page_view)
        window.present()
        self.addCleanup(window.destroy)
        return self.page_view

    def finish(self, run, *, failed=(), events=None, code=0, cancelled=False) -> None:
        for item in failed:
            run.on_event({"event": "done", "id": item, "ok": False, **(events or {}).get(item, {})})
        run.on_exit(code if not failed else 1, cancelled)

    def test_page_lists_rows_and_caramos_row(self) -> None:
        page = self.page()
        labels = self.labels(page)
        for text in ("The computer still updates itself in the background, as before. Here you update right away, "
                     "without waiting.", "Updates available", "Updated recently", "Zalo", "Firefox", "Krita", "GIMP",
                     "Version 26.11.20 is out; this computer has 26.10.11.",
                     "Version 147.0 is out; this computer has 146.0.", "System parts",
                     "2 parts, about 310 MB to download.", "CaramOS",
                     "A new version is out. It installs through the Update Center.", "Today",
                     "Zalo 26.11.20 and 42 system parts.", "Yesterday", "Google Chrome 132.0."):
            self.assertIn(text, labels)
        self.assertTrue(any(text.startswith("Last checked at 9:12") for text in labels))
        self.assertNotIn("The Linux kernel and graphics drivers update through the Update Manager.", labels)
        self.assertNotIn("The software list is more than a day old. Refreshing it needs the administrator password.",
                         labels)
        buttons = self.buttons(page)
        self.assertEqual(4, buttons.count("Update"))
        for text in ("Update all", "View", "Open the Update Center", "Check again"):
            self.assertIn(text, buttons)
        self.assertIn("suggested-action", self.button(page, "Update all").get_css_classes())

    def test_a_catalog_app_row_names_its_source(self) -> None:
        # Owner 14/12: VLC from Flathub is VLC's one row, with its source named as on its page.
        vlc = entry("catalog:vlc", "VLC", flatpak_id="org.videolan.VLC", flatpak_installation="system",
                    catalog_id="vlc", catalog_sources=("flathub",))
        page = self.page(FakeStore(make_view(apps=[(vlc, UpdateInfo("3.0.23", "3.0.24", 0, "flatpak"))])))
        self.assertIn("Source: Flathub. Version 3.0.24 is out; this computer has 3.0.23.", self.labels(page))

    def button(self, widget, label: str):
        return next(b for b in self.widgets(widget, self.Gtk.Button) if b.get_label() == label)

    def test_the_caramos_row_opens_the_update_center(self) -> None:
        page = self.page()
        self.click(page, "Open the Update Center")
        self.assertEqual(["update-center"], self.opened)

    def test_no_caramos_row_without_a_caramos_update(self) -> None:
        page = self.page(FakeStore(make_view(caramos=False)))
        self.assertNotIn("CaramOS", self.labels(page))
        self.assertNotIn("Open the Update Center", self.buttons(page))

    def test_the_kernel_sentence_shows_when_something_was_left_out(self) -> None:
        page = self.page(FakeStore(make_view(excluded=["linux-image-generic"])))
        self.assertIn("The Linux kernel and graphics drivers update through the Update Manager.", self.labels(page))

    def test_an_old_list_says_so(self) -> None:
        for age in (30.0, None):
            with self.subTest(age=age):
                page = self.page(FakeStore(make_view(age=age)))
                self.assertIn("The software list is more than a day old. Refreshing it needs the administrator "
                              "password.", self.labels(page))

    def test_nothing_to_update(self) -> None:
        page = self.page(FakeStore(make_view(apps=[], system=[], caramos=False), history=[]))
        labels = self.labels(page)
        self.assertIn("Everything on this computer is up to date.", labels)
        self.assertIn("Nothing was updated in the last 30 days.", labels)
        self.assertNotIn("Update all", self.buttons(page))
        self.assertNotIn("Update", self.buttons(page))

    def test_the_first_look_and_a_failed_look(self) -> None:
        store = FakeStore()
        store.updates, store.inventory, store.loading = None, None, True
        page = self.page(store)
        self.assertEqual("loading", page.state)
        store.loading, store.error = False, "the scan did not finish"
        store.change()
        self.assertEqual("error", page.state)
        self.click(page, "Try again")
        self.assertEqual([{"ram": False, "updates": "network"}], store.loads)
        store.updates, store.error = make_view(), ""
        store.change()
        self.assertEqual("page", page.state)
        self.assertIn("Firefox", self.labels(page))

    def test_check_again_refreshes_apt_only_when_old(self) -> None:
        page = self.page(FakeStore(make_view(age=30.0)))
        self.click(page, "Check again")
        self.assertEqual([("apt-refresh", [])], [(run.action, run.ids) for run in self.runs])
        self.assertEqual([], self.store.loads)   # the scan waits for the refresh
        self.finish(self.runs[0])
        self.assertEqual([{"ram": False, "updates": "network"}], self.store.loads)
        fresh = self.page(FakeStore(make_view(age=2.0)))
        self.click(fresh, "Check again")
        self.assertEqual([], [run for run in self.runs])
        self.assertEqual([{"ram": False, "updates": "network"}], self.store.loads)

    def test_check_again_with_an_unknown_age_refreshes_too(self) -> None:
        page = self.page(FakeStore(make_view(age=None)))
        self.click(page, "Check again")
        self.assertEqual([("apt-refresh", [])], [(run.action, run.ids) for run in self.runs])

    def test_a_refused_password_stops_check_again_and_a_failed_refresh_still_looks(self) -> None:
        page = self.page(FakeStore(make_view(age=30.0)))
        self.click(page, "Check again")
        self.finish(self.runs[0], cancelled=True)
        self.assertEqual([], self.store.loads)
        self.click(page, "Check again")
        self.finish(self.runs[1], failed=["packages"], events={"packages": {"code": "refresh-errors"}})
        self.assertEqual([{"ram": False, "updates": "network"}], self.store.loads)

    def test_update_all_is_one_batch_then_this_accounts_flatpaks(self) -> None:
        page = self.page()
        flatpaks: list[str] = []
        with patch("caramos_app_center.useractions.flatpak_user",
                   lambda verb, app_id: flatpaks.append(f"{verb} {app_id}") or True):
            self.click(page, "Update all")
            (run,) = self.runs
            self.assertEqual("batch", run.action)
            self.assertEqual(["recipe-reinstall=zalo-full", "pkg-upgrade=firefox", "pkg-upgrade=firefox-locale-vi",
                              "flathub-update=org.kde.krita", "pkg-upgrade=libc6", "pkg-upgrade=libcurl4t64"],
                             run.ids)
            self.assertEqual([], flatpaks)               # the helper first
            self.assertTrue(self.jobs.busy)
            self.assertFalse(self.button(page, "Update all").get_sensitive())   # one job at a time
            self.finish(run)
            wait_for(lambda: flatpaks and not self.jobs.busy)
            self.assertEqual(["update org.gimp.GIMP"], flatpaks)
            wait_for(lambda: self.store.loads)
        # The batch updated a Flatpak: the remote is asked again, or Krita's row would stay (R1).
        self.assertEqual([{"ram": False, "updates": "network"}], self.store.loads)
        self.assertEqual(1, self.changed)
        self.assertEqual([], self.failures)

    def krita_row(self, page):
        return next(r for r in self.widgets(page, self.Gtk.ListBoxRow) if getattr(r, "buttons", None)
                    and "Krita" in self.labels(r))

    def test_a_flatpak_update_that_worked_scans_with_the_network_and_a_failed_one_without(self) -> None:
        page = self.page()
        self.krita_row(page).buttons[0].emit("clicked")
        (run,) = self.runs
        self.assertEqual(("batch", ["flathub-update=org.kde.krita"]), (run.action, run.ids))
        self.finish(run)
        wait_for(lambda: self.store.loads and not self.jobs.busy)
        self.assertEqual([{"ram": False, "updates": "network"}], self.store.loads)
        self.store.loads.clear()
        self.store.updates = make_view()   # as the scan that follows would say, were Krita still out of date
        self.store.change()
        self.krita_row(page).buttons[0].emit("clicked")
        self.finish(self.runs[1], failed=["org.kde.krita"])
        wait_for(lambda: self.store.loads and not self.jobs.busy)
        self.assertEqual([{"ram": False, "updates": "local"}], self.store.loads)

    def test_an_update_of_packages_only_scans_without_the_network(self) -> None:
        page = self.page()
        row = next(r for r in self.widgets(page, self.Gtk.ListBoxRow) if getattr(r, "buttons", None)
                   and "Firefox" in self.labels(r))
        row.buttons[0].emit("clicked")
        self.finish(self.runs[0])
        wait_for(lambda: self.store.loads and not self.jobs.busy)
        self.assertEqual([{"ram": False, "updates": "local"}], self.store.loads)

    def test_an_own_flatpak_update_that_worked_scans_with_the_network(self) -> None:
        page = self.page()
        row = next(r for r in self.widgets(page, self.Gtk.ListBoxRow) if getattr(r, "buttons", None)
                   and "GIMP" in self.labels(r))
        with patch("caramos_app_center.useractions.flatpak_user", lambda verb, app_id: True):
            row.buttons[0].emit("clicked")
            wait_for(lambda: self.store.loads and not self.jobs.busy)
        self.assertEqual([{"ram": False, "updates": "network"}], self.store.loads)

    def test_a_failed_online_check_says_so_and_the_empty_list_does_not_claim_all_is_up_to_date(self) -> None:
        said = "Could not check online for new versions. Check the Internet connection, then press Check again."
        empty = make_view(apps=[], system=[], caramos=False)
        page = self.page(FakeStore(replace(empty, online_failed=True)))
        labels = self.labels(page)
        self.assertIn(said, labels)
        self.assertIn("No new versions found.", labels)
        self.assertNotIn("Everything on this computer is up to date.", labels)
        # The line follows "Last checked", or stands alone when there is none.
        self.assertLess(next(i for i, t in enumerate(labels) if t.startswith("Last checked")), labels.index(said))
        alone = self.page(FakeStore(replace(empty, online_failed=True, checked_at="")))
        self.assertIn(said, self.labels(alone))
        self.assertFalse(any(t.startswith("Last checked") for t in self.labels(alone)))

    def test_a_failed_online_check_keeps_the_rows_it_knows(self) -> None:
        page = self.page(FakeStore(replace(make_view(), online_failed=True)))
        labels = self.labels(page)
        self.assertIn("Firefox", labels)
        self.assertNotIn("No new versions found.", labels)   # there are rows: no empty-list sentence

    def test_a_good_check_shows_neither_sentence(self) -> None:
        page = self.page(FakeStore(make_view(apps=[], system=[], caramos=False)))
        labels = self.labels(page)
        self.assertIn("Everything on this computer is up to date.", labels)
        self.assertNotIn("No new versions found.", labels)
        self.assertFalse(any(t.startswith("Could not check online") for t in labels))

    def test_a_row_update_sends_only_its_items(self) -> None:
        page = self.page()
        row = next(r for r in self.widgets(page, self.Gtk.ListBoxRow) if getattr(r, "buttons", None)
                   and "Firefox" in self.labels(r))
        row.buttons[0].emit("clicked")
        (run,) = self.runs
        self.assertEqual(("batch", ["pkg-upgrade=firefox", "pkg-upgrade=firefox-locale-vi"]), (run.action, run.ids))
        self.assertEqual("Updating Firefox", self.jobs.state.title)

    def test_count_goes_down_when_the_update_job_ends(self) -> None:
        page = self.page(FakeStore(make_view(apps=ROWS[1:3], system=[])))
        before = updates.updates_count(self.store.updates)
        row = next(r for r in self.widgets(page, self.Gtk.ListBoxRow) if getattr(r, "buttons", None)
                   and "Firefox" in self.labels(r))
        row.buttons[0].emit("clicked")
        self.finish(self.runs[0])
        self.assertEqual(before - 1, updates.updates_count(self.store.updates))
        self.assertEqual([{"deb:firefox"}], [ids for ids, _system in self.store.dropped])
        self.assertEqual(["flatpak:org.kde.krita"], [e.id for e, _ in self.store.updates.apps])
        self.assertEqual([{"ram": False, "updates": "local"}], self.store.loads)   # the scan has not been answered

    def test_a_failed_row_stays_counted(self) -> None:
        page = self.page(FakeStore(make_view(apps=ROWS[1:3], system=[])))
        with patch("caramos_app_center.useractions.flatpak_user", lambda *args: True):
            self.click(page, "Update all")
            self.finish(self.runs[0], failed=["org.kde.krita"])
            wait_for(lambda: self.store.dropped)
        self.assertEqual([({"deb:firefox"}, False)], self.store.dropped)
        self.assertEqual(["flatpak:org.kde.krita"], [e.id for e, _ in self.store.updates.apps])

    def test_partly_updated_system_stays_counted(self) -> None:
        page = self.page(FakeStore(make_view(apps=[])))
        self.click(page, "Update all")
        self.finish(self.runs[0], failed=["libc6"])
        self.assertEqual([], self.store.dropped)
        self.assertEqual(2, len(self.store.updates.system))

    def test_a_failed_job_that_names_no_item_drops_nothing(self) -> None:
        page = self.page()
        with patch("caramos_app_center.useractions.flatpak_user", lambda *args: True):
            self.click(page, "Update all")
            self.finish(self.runs[0], code=1)   # not ok, and no item says what failed
            wait_for(lambda: self.store.loads and not self.jobs.busy)   # the page's _finish ran
        self.assertEqual([], self.store.dropped)

    def test_a_fully_updated_system_part_leaves(self) -> None:
        page = self.page(FakeStore(make_view(apps=[])))
        self.click(page, "Update all")
        self.finish(self.runs[0])
        self.assertEqual([(set(), True)], self.store.dropped)
        self.assertEqual(0, updates.updates_count(self.store.updates))

    def test_a_cancelled_job_drops_nothing(self) -> None:
        page = self.page()
        self.click(page, "Update all")
        self.finish(self.runs[0], cancelled=True)
        self.assertEqual([], self.store.dropped)

    def test_hidden_window_still_drops_and_rescans(self) -> None:
        page = self.page(FakeStore(make_view(apps=ROWS[1:2], system=[])))
        self.click(page, "Update all")
        page.get_root().set_visible(False)
        self.finish(self.runs[0])
        self.assertEqual([({"deb:firefox"}, False)], self.store.dropped)
        self.assertEqual([{"ram": False, "updates": "local"}], self.store.loads)
        self.assertEqual(0, self.changed)

    def test_a_user_flatpak_row_needs_no_helper(self) -> None:
        page = self.page()
        done: list[str] = []
        row = next(r for r in self.widgets(page, self.Gtk.ListBoxRow) if getattr(r, "buttons", None)
                   and "GIMP" in self.labels(r))
        with patch("caramos_app_center.useractions.flatpak_user",
                   lambda verb, app_id: done.append(f"{verb} {app_id}") or True):
            row.buttons[0].emit("clicked")
            self.assertEqual([], list(self.runs))
            wait_for(lambda: done and not self.jobs.busy)
        self.assertEqual(["update org.gimp.GIMP"], done)

    def test_a_cancelled_password_says_nothing_changed_and_skips_the_flatpaks(self) -> None:
        page = self.page()
        with patch("caramos_app_center.useractions.flatpak_user", lambda *args: self.fail("no password, no update")):
            self.click(page, "Update all")
            self.finish(self.runs[0], cancelled=True)
            settle(0.2)
        self.assertEqual([], self.failures)
        self.assertEqual([{"ram": False, "updates": "local"}], self.store.loads)

    def test_a_package_the_helper_left_out_says_to_use_the_update_manager(self) -> None:
        page = self.page()
        self.click(page, "Update all")
        events = {name: {"code": "would-remove", "error": "this needs other software removed"}
                  for name in ("firefox", "firefox-locale-vi")}
        with patch("caramos_app_center.useractions.flatpak_user", lambda *args: True):
            self.finish(self.runs[0], failed=["firefox", "firefox-locale-vi"], events=events)
            wait_for(lambda: self.failures and not self.jobs.busy)
        ((action, name, steps, result, _when),) = self.failures
        self.assertEqual(("update", "Firefox"), (action, name))   # one row failed: it is named
        self.assertEqual(["firefox", "firefox-locale-vi"], result.failed)
        self.assertEqual({"firefox", "firefox-locale-vi"}, page.blocked)
        # The next scan shows the page again: the row says why, has no Update button, and is not sent again.
        self.store.updates = make_view()   # what the scan would find
        self.store.change()
        page._drawn = None
        page._on_store()
        self.assertIn("Needs updating through the Update Manager.", self.labels(page))
        self.assertEqual(3, self.buttons(page).count("Update"))
        from caramos_app_center import rowmodel

        (_verb, items), = rowmodel.updates_steps(self.store.updates, skip=page.blocked)
        self.assertNotIn("pkg-upgrade=firefox", items)

    def test_a_failed_update_all_reports_through_the_window(self) -> None:
        page = self.page()
        self.click(page, "Update all")
        with patch("caramos_app_center.useractions.flatpak_user", lambda *args: False):
            self.finish(self.runs[0], failed=["libc6", "recipe-reinstall"], events={"libc6": {"code": "locked"}})
            wait_for(lambda: self.failures and not self.jobs.busy)
        ((action, name, steps, result, _when),) = self.failures
        self.assertEqual(("update-all", ""), (action, name))
        self.assertIn("org.gimp.GIMP", result.failed)   # this account's Flatpak failed too
        self.assertEqual([("batch", self.runs[0].ids), ("flatpak-user", ["org.gimp.GIMP"])], steps)

    def test_no_button_works_while_a_job_runs(self) -> None:
        page = self.page()
        self.jobs.start([("pkg-upgrade", ["nginx"])], title="Updating nginx", entry_ids=(), on_done=lambda r: None)
        for text in ("Update all", "Check again"):
            self.assertFalse(self.button(page, text).get_sensitive(), text)
        self.assertTrue(all(not b.get_sensitive() for b in self.widgets(page, self.Gtk.Button)
                            if b.get_label() == "Update"))
        self.runs[0].on_exit(0, False)
        self.assertTrue(self.button(page, "Update all").get_sensitive())

    def test_nothing_left_to_update_says_so_and_looks_again(self) -> None:
        page = self.page(FakeStore(make_view(apps=[ROWS[1]], system=[], caramos=False)))
        page.store.updates = replace(page.store.updates, apps=[])   # the newer version came meanwhile
        page.update_all()
        self.assertEqual([], list(self.runs))
        self.assertEqual([{"ram": False, "updates": "local"}], self.store.loads)

    def test_the_memory_use_stays_in_the_scan_after_an_update(self) -> None:
        page = self.page()
        self.store.inventory = type("Inventory", (), {"entries": [replace(FIREFOX, ram_bytes=5)]})()
        self.click(page, "Update all")
        with patch("caramos_app_center.useractions.flatpak_user", lambda *args: True):
            self.finish(self.runs[0])
            wait_for(lambda: self.store.loads and not self.jobs.busy)
        self.assertEqual([{"ram": True, "updates": "network"}], self.store.loads)

    def test_caramos_installs_system_updates_by_itself(self) -> None:
        """caramos-ota 1.5.4.9 (CaramOS #176): it installs system updates and the kernel by itself, and Linux Mint's
        Update Manager is hidden. The page says so, and that what is updated here waits while it installs."""

        from caramos_app_center import system_updates

        on = system_updates.BackgroundUpdates(available=True, enabled=True)
        with patch.object(system_updates, "state", lambda: on), patch.object(system_updates, "running", lambda: True):
            page = self.page(FakeStore(make_view(excluded=["linux-image-generic"])))
            labels = self.labels(page)
            self.click(page, "View")
            system = self.labels(page.navigation.get_visible_page())
        intro = ("CaramOS installs system updates by itself every day, the Linux kernel included. Here you update "
                 "right away, without waiting.")
        running = "CaramOS is installing system updates right now. What you update here waits until it is done."
        for text in (intro, running, "CaramOS installs the Linux kernel by itself with the system updates. Graphics "
                     "drivers update through Driver Check."):
            self.assertIn(text, labels)
        self.assertFalse([text for text in labels if "Update Manager" in text])
        self.assertIn(intro, system)
        self.assertIn(running, system)
        self.assertIn("2 parts, about 310 MB to download.", system)

    def test_the_switch_off_says_where_to_turn_it_on(self) -> None:
        from caramos_app_center import system_updates

        off = system_updates.BackgroundUpdates(available=True, enabled=False)
        with patch.object(system_updates, "state", lambda: off), patch.object(system_updates, "running", lambda: False):
            labels = self.labels(self.page(FakeStore(make_view(excluded=["linux-image-generic"]))))
        self.assertIn("The Linux kernel installs with the automatic system updates: turn them on in the Update Center. "
                      "Graphics drivers update through Driver Check.", labels)
        self.assertNotIn("CaramOS is installing system updates right now. What you update here waits until it is "
                         "done.", labels)

    def test_system_parts_page_lists_each_part_with_update(self) -> None:
        from caramos_app_center.ui.updates import SystemUpdatesPage

        page = self.page()
        self.click(page, "View")
        system = page.navigation.get_visible_page()
        self.assertIsInstance(system, SystemUpdatesPage)
        labels = self.labels(system)
        for text in ("libc6", "libcurl4t64", "A fix for version 2.39 is out.",
                     "2 parts, about 310 MB to download."):
            self.assertIn(text, labels)
        self.assertEqual(2, self.buttons(system).count("Update"))
        self.assertIn("Update all", self.buttons(system))
        row = next(r for r in self.widgets(system, self.Gtk.ListBoxRow) if "libc6" in self.labels(r))
        row.buttons[0].emit("clicked")
        self.assertEqual(("batch", ["pkg-upgrade=libc6"]), (self.runs[0].action, self.runs[0].ids))
        self.finish(self.runs[0])
        wait_for(lambda: self.store.loads)
        self.click(system, "Update all")
        self.assertEqual(("batch", ["pkg-upgrade=libc6", "pkg-upgrade=libcurl4t64"]),
                         (self.runs[1].action, self.runs[1].ids))

    def test_the_system_page_follows_the_scan_and_closes_when_nothing_is_left(self) -> None:
        page = self.page()
        self.click(page, "View")
        self.store.updates = make_view(system=SYSTEM[:1])
        self.store.change()
        self.assertEqual(1, self.buttons(page.navigation.get_visible_page()).count("Update"))
        self.store.updates = make_view(system=[])
        self.store.change()
        self.assertEqual("updates", page.navigation.get_visible_page().get_tag())

    def test_a_scan_that_fails_meanwhile_keeps_the_list_and_says_so_once(self) -> None:
        page = self.page()
        self.store.error = "boom"
        self.store.change()
        self.assertIsNotNone(page.error_toast)
        first = page.error_toast
        self.store.change()
        self.assertIs(first, page.error_toast)
        self.assertIn("Firefox", self.labels(page))

    def test_busy_and_loading_leave_check_again_dim(self) -> None:
        page = self.page()
        self.store.loading = True
        self.store.change()
        self.assertFalse(page.check_button.get_sensitive())
        self.store.loading = False
        self.store.change()
        self.assertTrue(page.check_button.get_sensitive())


if __name__ == "__main__":
    unittest.main()
