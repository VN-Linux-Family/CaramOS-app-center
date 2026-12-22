"""The Installed list (ui/installed.py): the two tabs, their sections, filters, the libraries page and the row buttons,
over the Cinnamon scan fixture in a fake store. GTK tests skip without a display. Tests run without a .mo file, so
they assert the English msgids."""

from __future__ import annotations

import os
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path
from unittest.mock import Mock, patch

import display_lock  # noqa: F401 - one test run at a time on this X server (display_lock.py)
from caramos_app_center import texts
from caramos_app_center.inventory import parse_scan_output
from caramos_app_center.model import Entry, Kind, Origin, Tab, UpdateInfo
from test_search_view import NEEDS_DISPLAY, GtkCase, typing_with_preedit, wait_for

ROOT = Path(__file__).parents[1]
FIXTURE = ROOT / "tests/data/inventory/cinnamon/scan.json"
# The fixture's names for deb:nginx and deb:git (classify.json names them).
NGINX, GIT = "Máy chủ web nginx", "Quản lý mã nguồn Git"


class FakeStore:
    """What InventoryStore shows the view: the scan's inventory, the loading flag and the error."""

    def __init__(self) -> None:
        self.inventory = parse_scan_output(FIXTURE.read_text(encoding="utf-8"))[0]
        self.loading = False
        self.error = ""
        self.loads: list[dict] = []
        self.subscribers: list = []

    def subscribe(self, callback) -> None:
        self.subscribers.append(callback)

    def load(self, *, ram: bool = False, updates: str = "local") -> None:
        self.loads.append({"ram": ram, "updates": updates})

    def change(self) -> None:
        for callback in self.subscribers:
            callback()

    def entry(self, name: str) -> Entry:
        return next(e for e in self.inventory.entries if e.name == name)

    def give_update(self, *names: str) -> None:
        offer = UpdateInfo("1.0", "2.0", 1000, "apt")
        self.inventory = replace(self.inventory, entries=[replace(e, update=offer) if e.name in names else e
                                                          for e in self.inventory.entries])


class FakeJobs:
    def __init__(self) -> None:
        self.busy = False
        self.state = None


@NEEDS_DISPLAY
class InstalledViewTests(GtkCase):
    def view(self, store: FakeStore | None = None):
        from caramos_app_center.ui.installed import InstalledView

        self.store = store or FakeStore()
        self.jobs = FakeJobs()
        self.opened: list[str] = []
        self.actions: list[tuple[str, str]] = []
        self.site_searches: list[str] = []
        view = InstalledView(self.store, self.jobs, on_open_entry=lambda entry: self.opened.append(entry.id),
                             on_action=lambda entry, action: self.actions.append((entry.id, action)),
                             on_search_site=self.site_searches.append)
        window = self.Gtk.Window()
        window.set_child(view)
        self.addCleanup(window.destroy)
        return view

    def show_system(self, view) -> None:
        view.show_tab(Tab.SYSTEM)

    def names(self, view, tab: Tab, section: str) -> list[str]:
        return [row.entry.name for row in view.section_rows(tab).get(section, [])]

    def test_yours_tab_sections_in_order(self) -> None:
        view = self.view()
        self.assertEqual(["windows", "background", "commands"], list(view.section_rows(Tab.YOURS)))
        titles = self.labels(view)
        order = [titles.index(t) for t in ("Apps", "Runs in the background, no window",
                                           "Terminal commands")]
        self.assertEqual(sorted(order), order)
        self.assertIn("Zalo", self.names(view, Tab.YOURS, "windows"))
        self.assertIn(NGINX, self.names(view, Tab.YOURS, "background"))
        self.assertEqual([GIT], self.names(view, Tab.YOURS, "commands"))
        self.assertIn(f"{len(self.names(view, Tab.YOURS, 'windows'))} apps", titles)
        # Sorted by name, without regard to accents.
        windows = self.names(view, Tab.YOURS, "windows")
        self.assertEqual(sorted(windows, key=lambda n: texts.fold(n)), windows)

    def test_a_catalog_app_from_another_source_is_one_row_with_its_source(self) -> None:
        # Owner 14/12: VLC from Flathub and Ubuntu's GIMP are the catalog's VLC and GIMP, one row each, the source
        # named as on their pages.
        store = FakeStore()
        vlc = Entry(id="catalog:vlc", name="VLC", kind=Kind.APP, tab=Tab.YOURS, section="windows",
                    origin=Origin.FLATHUB, flatpak_id="org.videolan.VLC", flatpak_installation="system",
                    catalog_id="vlc", catalog_sources=("flathub",), explanation="Plays videos.")
        gimp = Entry(id="catalog:gimp", name="GIMP", kind=Kind.APP, tab=Tab.YOURS, section="windows",
                     origin=Origin.DISTRO, packages=("gimp",), catalog_id="gimp", catalog_sources=("ubuntu", "flathub"),
                     explanation="Edits photos.")
        store.inventory = replace(store.inventory, entries=[*store.inventory.entries, vlc, gimp])
        view = self.view(store)
        labels = self.labels(view)
        self.assertIn("Source: Flathub. Plays videos.", labels)
        self.assertIn("Source: Ubuntu software archive, Flathub. Edits photos.", labels)
        self.assertEqual(1, self.names(view, Tab.YOURS, "windows").count("VLC"))

    def test_system_tab_has_libraries_row_with_count(self) -> None:
        view = self.view()
        self.show_system(view)
        sections = list(view.section_rows(Tab.SYSTEM))
        self.assertEqual(["caramos", "session", "services", "settings", "drivers"], sections)
        self.assertIn("Libraries and shared parts", self.labels(view))
        self.assertTrue(any(text.startswith("1,024 parts, about ") for text in self.labels(view)))
        self.assertIn("View", self.buttons(view))

    def test_system_sections_fold_and_start_folded(self) -> None:
        view = self.view()
        self.show_system(view)
        expanders = self.widgets(view, self.Adw.ExpanderRow)
        self.assertEqual(sorted(view.section_rows(Tab.SYSTEM)), sorted(view.expanders))
        self.assertEqual(len(view.expanders), len(expanders))
        self.assertTrue(all(row.get_expanded() is False for row in expanders))
        for name, rows in view.section_rows(Tab.SYSTEM).items():
            self.assertEqual(f"{len(rows)} items" if len(rows) != 1 else "1 item", view.expanders[name].get_subtitle())

    def test_an_opened_section_stays_open_after_a_redraw(self) -> None:
        view = self.view()
        self.show_system(view)
        view.expanders["services"].set_expanded(True)
        self.store.change()
        self.assertTrue(view.expanders["services"].get_expanded())
        self.assertFalse(view.expanders["drivers"].get_expanded())

    def test_rows_in_a_folded_section_still_open_their_page(self) -> None:
        view = self.view()
        self.show_system(view)
        view.expanders["drivers"].set_expanded(True)
        first = view.section_rows(Tab.SYSTEM)["drivers"][0]
        first.get_parent().emit("row-activated", first)
        self.assertEqual([first.entry.id], self.opened)

    def test_search_opens_sections_with_matches(self) -> None:
        view = self.view()
        self.show_system(view)
        view.search("Cảm biến nhiệt độ")
        self.assertEqual(["Cảm biến nhiệt độ"], self.names(view, Tab.SYSTEM, "services"))
        self.assertEqual(["services"], list(view.expanders))
        self.assertTrue(view.expanders["services"].get_expanded())

    def test_clearing_the_search_restores_the_folds(self) -> None:
        view = self.view()
        self.show_system(view)
        view.expanders["drivers"].set_expanded(True)
        view.search("Cảm biến nhiệt độ")
        view.search("")
        self.assertEqual(["drivers"], [name for name, row in view.expanders.items() if row.get_expanded()])

    def test_no_match_offers_find_apps(self) -> None:
        view = self.view()
        view.search("zzzz")
        self.assertIn("Search Find apps for “zzzz”", self.buttons(view))
        self.click(view, "Search Find apps for “zzzz”")
        self.assertEqual(["zzzz"], self.site_searches)

    def found(self, view, tab: Tab) -> list[str]:
        return [row.entry.name for rows in view.section_rows(tab).values() for row in rows]

    def test_the_list_filters_by_the_word_the_input_method_holds(self) -> None:
        """Lotus holds the word being typed as the preedit, outside the box's text: both tabs filter by it after the
        box's search delay, as for a change of the text, and the button of a search that found nothing passes it on.
        The box's text stays empty until Lotus commits the word, which then is in the text only."""

        for tab, word, section, name in ((Tab.YOURS, "zalo", "windows", "Zalo"),
                                         (Tab.SYSTEM, "nhiệt", "services", "Cảm biến nhiệt độ")):
            with self.subTest(tab.value):
                view = self.view()
                view.show_tab(tab)
                view.search_bar.set_search_mode(True)
                everything = self.found(view, tab)
                lotus = typing_with_preedit(self, view.entry)
                lotus.type(word)
                self.assertEqual(everything, self.found(view, tab))   # not before the box's search delay
                wait_for(lambda: list(view.section_rows(tab)) == [section])
                self.assertIn(name, self.found(view, tab))
                self.assertLess(len(self.found(view, tab)), len(everything))
                self.assertEqual("", view.entry.get_text())
                lotus.type("qq")
                wait_for(lambda: "Nothing matches" in self.labels(view))
                self.click(view, f"Search Find apps for “{word}qq”")
                self.assertEqual([f"{word}qq"], self.site_searches)
                self.assertEqual("", view.entry.get_text())
                lotus.type(" ")   # Lotus commits the word
                wait_for(lambda: view.query == f"{word}qq ")
                self.assertEqual((f"{word}qq ", ""), (view.entry.get_text(), view.preedit.word))

    def test_the_libraries_page_filters_by_the_word_the_input_method_holds(self) -> None:
        """The box of the libraries page too: its list filters by the word held, after the box's search delay, and by
        the same words once Lotus commits the word into the text."""

        from caramos_app_center.ui.installed import LibrariesPage

        entries = [e for e in FakeStore().inventory.entries if e.section == "libraries"]
        page = LibrariesPage(entries)
        navigation = self.Adw.NavigationView()
        navigation.add(page)
        window = self.Gtk.Window(child=navigation)
        self.addCleanup(window.destroy)
        expected = len([e for e in entries if "nen" in texts.fold(" ".join((e.name, e.explanation, *e.packages)))])
        self.assertTrue(0 < expected < len(entries))
        lotus = typing_with_preedit(self, page.entry)
        lotus.type("nen")
        self.assertEqual(len(entries), page.visible_count())   # not before the box's search delay
        wait_for(lambda: page.visible_count() == expected)
        self.assertEqual("", page.entry.get_text())
        searched = []
        page.entry.connect("search-changed", lambda entry: searched.append(entry.get_text()))
        lotus.type(" ")   # Lotus commits the word
        wait_for(lambda: searched)
        self.assertEqual((["nen "], "", expected), (searched, page.preedit.word, page.visible_count()))

    def test_libraries_view_button_opens_the_page(self) -> None:
        view = self.view()
        self.show_system(view)
        self.click(view, "View")
        page = view.navigation.get_visible_page()
        self.assertEqual("Libraries and shared parts", page.get_title())
        self.assertEqual(1024, page.visible_count())
        self.assertEqual([], [b for b in self.buttons(page)])   # no buttons in this list

    def test_libraries_page_searches_without_accents(self) -> None:
        from caramos_app_center.ui.installed import LibrariesPage

        entries = [e for e in FakeStore().inventory.entries if e.section == "libraries"]
        opened: list[str] = []
        page = LibrariesPage(entries, on_open_entry=lambda entry: opened.append(entry.id))
        self.assertEqual(len(entries), page.visible_count())
        page.search("NEN")
        expected = [e for e in entries if "nen" in texts.fold(
            " ".join((e.name, e.explanation, *e.packages)))]
        self.assertEqual(len(expected), page.visible_count())
        page.search("zzzqqq")
        self.assertEqual(0, page.visible_count())
        page.search("")
        page.activate_row(0)
        self.assertEqual([entries[0].id], opened)

    def test_filter_updates_only(self) -> None:
        store = FakeStore()
        store.give_update("Firefox", "Zalo", NGINX)
        view = self.view(store)
        view.set_filter("updates")
        found = sorted(row.entry.name for rows in view.section_rows(Tab.YOURS).values() for row in rows)
        self.assertEqual(sorted(["Firefox", "Zalo", NGINX]), found)
        update_buttons = [b for b in self.widgets(view, self.Gtk.Button) if b.get_label() == "Update"]
        self.assertEqual(3, len(update_buttons))
        # The system tab has nothing with an update: the status page.
        self.show_system(view)
        self.assertEqual({}, view.section_rows(Tab.SYSTEM))
        self.assertIn("Nothing matches", self.labels(view))

    def test_filter_updates_lists_the_system_parts_as_the_sidebar_counts_them(self) -> None:
        # Owner check 13/12: "Updates available" listed 5 apps while the sidebar said 6: the sidebar counts the
        # system parts as one more row (updates.updates_count). The filter shows that row too, with View.
        from caramos_app_center.updates import UpdatesView, updates_count

        store = FakeStore()
        store.give_update("Firefox", "Zalo")
        entries = [e for e in store.inventory.entries if e.update is not None and e.tab is Tab.YOURS]
        store.updates = UpdatesView([(e, e.update) for e in entries], [("libc6", "2.39-0ubuntu8", "2.39-0ubuntu9")],
                                    3_000_000, [], False, "", None)
        opened: list[str] = []
        from caramos_app_center.ui.installed import InstalledView

        view = InstalledView(store, FakeJobs(), on_open_entry=lambda entry: None, on_action=lambda e, a: None,
                             on_open_system_updates=lambda: opened.append("system"))
        window = self.Gtk.Window()
        window.set_child(view)
        self.addCleanup(window.destroy)
        view.set_filter("updates")
        apps = [row.entry.name for rows in view.section_rows(Tab.YOURS).values() for row in rows]
        labels = self.labels(view)
        self.assertIn("System parts", labels)
        self.assertIn("1 part, about 3 MB to download.", labels)
        self.assertEqual(1, labels.count("System parts"))   # the row's name, no section title over it
        self.assertEqual(updates_count(store.updates), len(apps) + 1)
        view_button = next(b for b in self.widgets(view, self.Gtk.Button) if b.get_label() == "View")
        view_button.emit("clicked")
        self.assertEqual(["system"], opened)
        # Without system parts to update, or with another filter, the row is not there.
        store.updates = replace(store.updates, system=[])
        store.change()
        self.assertNotIn("System parts", self.labels(view))
        store.updates = replace(store.updates, system=[("libc6", "1", "2")])
        view.set_filter("all")
        self.assertNotIn("System parts", self.labels(view))

    def test_an_appimage_outside_the_home_folder_has_no_remove_button(self) -> None:
        # Ruling R61: this account removes an AppImage that no catalog app owns only inside the home folder.
        home = tempfile.TemporaryDirectory()
        self.addCleanup(home.cleanup)
        environ = patch.dict(os.environ, {"HOME": home.name})
        environ.start()
        self.addCleanup(environ.stop)
        path = f"{home.name}/Apps/Tool.AppImage"
        mine = Entry(id=f"appimage:{path}", name="Tool", kind=Kind.APP, tab=Tab.YOURS, section="windows",
                     origin=Origin.APPIMAGE, user_installed=True, appimage=path)
        other = replace(mine, id="appimage:/opt/Other.AppImage", name="Other", appimage="/opt/Other.AppImage")
        store = FakeStore()
        store.inventory = replace(store.inventory, entries=[*store.inventory.entries, mine, other])
        view = self.view(store)
        rows = {row.entry.name: row for rows in view.section_rows(Tab.YOURS).values() for row in rows}
        self.assertEqual(["Remove"], self.buttons(rows["Tool"]))
        self.assertEqual([], self.buttons(rows["Other"]))

    def test_nothing_matches_status_page(self) -> None:
        view = self.view()
        view.search("zzzqqq")
        self.assertEqual({}, view.section_rows(Tab.YOURS))
        self.assertIn("Nothing matches", self.labels(view))
        view.search("")
        self.assertNotIn("Nothing matches", self.labels(view))

    def test_search_ignores_accents_and_looks_in_the_sentence(self) -> None:
        view = self.view()
        view.search("TEP")   # "Tệp"
        found = [row.entry.name for rows in view.section_rows(Tab.YOURS).values() for row in rows]
        self.assertIn("Tệp", found)

    def test_sort_by_disk_shows_the_size_at_the_right(self) -> None:
        view = self.view()
        self.assertTrue(all(row.hint == "" for row in view.section_rows(Tab.YOURS)["windows"]))
        view.set_sort("disk")
        windows = view.section_rows(Tab.YOURS)["windows"]
        sizes = [row.entry.disk_bytes for row in windows]
        self.assertEqual(sorted(sizes, reverse=True), sizes)
        self.assertEqual([texts.amount_text(size) for size in sizes], [row.hint for row in windows])
        self.assertIn(windows[0].hint, self.labels(windows[0]))

    def test_locked_row_shows_only_needed_by_the_system(self) -> None:
        # The mock-up of spec 7.4: the locked Tệp row has no button at all, neither Reinstall nor Remove.
        view = self.view()
        files = next(row for row in view.section_rows(Tab.YOURS)["windows"] if row.entry.name == "Tệp")
        self.assertEqual([], [b.action for b in files.buttons])
        self.assertEqual("Needed by the system", files.status)
        self.assertIn("Needed by the system", self.labels(files))
        zalo = next(row for row in view.section_rows(Tab.YOURS)["windows"] if row.entry.name == "Zalo")
        self.assertIn("remove", [b.action for b in zalo.buttons])

    def test_busy_job_desensitizes_buttons(self) -> None:
        view = self.view()
        zalo = next(row for row in view.section_rows(Tab.YOURS)["windows"] if row.entry.name == "Zalo")
        buttons = [b for b in self.widgets(zalo, self.Gtk.Button)]
        self.assertTrue(buttons and all(b.get_sensitive() for b in buttons))
        self.jobs.busy = True
        view.on_job_change()
        self.assertTrue(all(not b.get_sensitive() for b in self.widgets(zalo, self.Gtk.Button)))
        self.assertEqual("Wait until the current job is done",
                         self.widgets(zalo, self.Gtk.Button)[0].get_tooltip_text())
        self.jobs.busy = False
        view.on_job_change()
        self.assertTrue(all(b.get_sensitive() for b in self.widgets(zalo, self.Gtk.Button)))

    def test_the_row_of_the_entry_a_job_works_on_shows_how_far_it_is(self) -> None:
        view = self.view()
        rows = view.section_rows(Tab.YOURS)["windows"]
        zalo = next(row for row in rows if row.entry.name == "Zalo")
        other = next(row for row in rows if row.entry.name != "Zalo" and row.buttons)
        self.jobs.busy = True
        view.on_job_change((zalo.entry.id, "remove", 45))
        self.assertEqual([], self.widgets(zalo, self.Gtk.Button))
        self.assertIn("Removing… 45%", self.labels(zalo))
        self.assertTrue(all(not b.get_sensitive() for b in self.widgets(other, self.Gtk.Button)))
        view.on_job_change((zalo.entry.id, "remove", None))   # the percent is not known (yet)
        self.assertIn("Removing…", self.labels(zalo))
        self.jobs.busy = False
        view.on_job_change(None)
        self.assertNotIn("Removing…", self.labels(zalo))
        self.assertTrue(self.widgets(zalo, self.Gtk.Button)
                        and all(b.get_sensitive() for b in self.widgets(zalo, self.Gtk.Button)))

    def test_busy_from_the_start(self) -> None:
        from caramos_app_center.ui.installed import InstalledView

        store, jobs = FakeStore(), FakeJobs()
        jobs.busy = True
        view = InstalledView(store, jobs, on_open_entry=lambda entry: None, on_action=lambda entry, action: None)
        window = self.Gtk.Window()
        window.set_child(view)
        self.addCleanup(window.destroy)
        zalo = next(row for row in view.section_rows(Tab.YOURS)["windows"] if row.entry.name == "Zalo")
        self.assertTrue(all(not b.get_sensitive() for b in self.widgets(zalo, self.Gtk.Button)))

    def test_button_clicks_and_row_activation_reach_the_window(self) -> None:
        view = self.view()
        zalo = next(row for row in view.section_rows(Tab.YOURS)["windows"] if row.entry.name == "Zalo")
        for button in self.widgets(zalo, self.Gtk.Button):
            if button.get_label() == "Remove":
                button.emit("clicked")
        self.assertEqual([("catalog:zalo-full", "remove")], self.actions)
        self.assertEqual([], self.opened)
        zalo.get_parent().emit("row-activated", zalo)
        self.assertEqual(["catalog:zalo-full"], self.opened)

    def test_stopped_services_behind_button(self) -> None:
        view = self.view()
        self.show_system(view)
        shown = self.names(view, Tab.SYSTEM, "services")
        self.assertIn("Show stopped services too", self.buttons(view))
        self.click(view, "Show stopped services too")
        everything = self.names(view, Tab.SYSTEM, "services")
        self.assertGreater(len(everything), len(shown))
        self.assertTrue(set(shown) <= set(everything))
        self.assertNotIn("Show stopped services too", self.buttons(view))

    def test_quiet_services_follow_the_real_unit_states(self) -> None:
        from caramos_app_center import rowmodel

        view = self.view()
        self.show_system(view)
        inventory = self.store.inventory
        quiet = rowmodel.quiet_service_ids(inventory.entries, inventory.units)
        shown_ids = {row.entry.id for row in view.section_rows(Tab.SYSTEM)["services"]}
        self.assertTrue(quiet)
        self.assertEqual(set(), quiet & shown_ids)

    def test_narrow_window_folds_the_buttons_into_one_menu(self) -> None:
        view = self.view()
        zalo = next(row for row in view.section_rows(Tab.YOURS)["windows"] if row.entry.name == "Zalo")
        self.assertGreaterEqual(len(self.widgets(zalo, self.Gtk.Button)), 2)
        self.assertEqual([], self.widgets(zalo, self.Gtk.MenuButton))
        view.compact = True
        self.assertEqual(1, len(self.widgets(zalo, self.Gtk.MenuButton)))
        menu, = self.widgets(zalo, self.Gtk.MenuButton)
        menu.set_active(True)   # its tooltip would show over the menu's buttons (owner check 13/12)
        self.assertIsNone(menu.get_tooltip_text())
        menu.set_active(False)
        self.assertEqual("Actions for Zalo", menu.get_tooltip_text())
        self.assertEqual([], [b for b in self.widgets(zalo, self.Gtk.Button) if b.get_label()
                              and b.get_ancestor(self.Gtk.Popover) is None])
        view.compact = False
        self.assertEqual([], self.widgets(zalo, self.Gtk.MenuButton))

    def test_a_tool_row_keeps_its_single_button_when_narrow(self) -> None:
        view = self.view()
        self.show_system(view)
        view.compact = True
        update_center = next(row for row in view.section_rows(Tab.SYSTEM)["caramos"]
                             if row.entry.tool == "update-center")
        self.assertEqual(["Open the Update Center"], [b.get_label() for b in self.widgets(update_center,
                                                                                         self.Gtk.Button)])

    def test_loading_and_error_states(self) -> None:
        store = FakeStore()
        store.inventory = None
        store.loading = True
        view = self.view(store)
        self.assertEqual("loading", view.state)
        self.assertIn("Looking at what this computer has…", self.labels(view))
        store.loading, store.error = False, "dpkg-query: boom"
        store.change()
        self.assertEqual("error", view.state)
        shown = self.labels(view)
        self.assertNotIn("dpkg-query: boom", shown)
        self.assertIn("Try again", self.buttons(view))
        self.click(view, "Try again")
        self.assertEqual([{"ram": True, "updates": "local"}], store.loads)
        store.inventory = FakeStore().inventory
        store.error = ""
        store.change()
        self.assertEqual("lists", view.state)

    def test_a_scan_error_with_a_list_showing_keeps_the_list_and_offers_a_toast(self) -> None:
        view = self.view()
        window = view.get_root()
        before = len(self.names(view, Tab.YOURS, "windows"))
        self.assertIsNone(view.error_toast)
        self.store.error = "dpkg-query: boom"
        self.store.change()
        self.assertEqual("lists", view.state)
        self.assertEqual(before, len(self.names(view, Tab.YOURS, "windows")))
        toast = view.error_toast
        self.assertIsNotNone(toast)
        self.assertEqual("Something went wrong while reading what is installed. Try again.", toast.get_title())
        self.assertEqual("Try again", toast.get_button_label())
        self.assertNotIn("dpkg-query: boom", toast.get_title())
        view.toasts.add_toast(toast)
        toast.emit("button-clicked")
        self.assertEqual([{"ram": True, "updates": "local"}], self.store.loads)
        # The same error is not announced twice, and a good scan clears it.
        view.error_toast = None
        self.store.change()
        self.assertIsNone(view.error_toast)
        self.store.error = ""
        self.store.change()
        self.assertIsNone(view.error_toast)

    def test_a_repeated_failure_toasts_again_after_a_retry(self) -> None:
        view = self.view()
        self.store.error = "boom"
        self.store.change()
        first = view.error_toast
        self.assertIsNotNone(first)
        # Try again: the store starts loading (its error stays until the scan ends), then fails the same way.
        view.error_toast = None
        self.store.loading = True
        self.store.change()
        self.assertIsNone(view.error_toast)
        self.store.loading = False
        self.store.change()
        self.assertIsNotNone(view.error_toast)
        self.assertIsNot(first, view.error_toast)

    def test_the_error_page_shows_the_spinner_while_a_retry_runs(self) -> None:
        store = FakeStore()
        store.inventory = None
        store.error = "boom"
        view = self.view(store)
        self.assertEqual("error", view.state)
        store.loading = True   # the store keeps the old error while it loads again
        store.change()
        self.assertEqual("loading", view.state)
        self.assertEqual("loading", view.states.get_visible_child_name())
        store.loading = False
        store.change()
        self.assertEqual("error", view.state)

    def test_a_new_scan_keeps_tab_filter_sort_search_and_scroll(self) -> None:
        view = self.view()
        window = view.get_root()
        window.set_default_size(900, 500)
        window.present()
        wait_for(lambda: view.get_width() > 0)
        view.search("a")
        view.set_sort("name")
        view.set_filter("all")
        scroller = self.widgets(view.tabs[Tab.YOURS], self.Gtk.ScrolledWindow)[0]
        wait_for(lambda: scroller.get_vadjustment().get_upper() > scroller.get_vadjustment().get_page_size() + 300)
        scroller.get_vadjustment().set_value(300)
        wait_for(lambda: scroller.get_vadjustment().get_value() == 300)
        self.store.inventory = replace(self.store.inventory, entries=list(self.store.inventory.entries))
        self.store.change()
        wait_for(lambda: abs(self.widgets(view.tabs[Tab.YOURS], self.Gtk.ScrolledWindow)[0]
                              .get_vadjustment().get_value() - 300) < 1)
        self.assertEqual(("a", "name", "all", "yours"),
                         (view.query, view.sort_key, view.filter_key, view.pages.get_visible_child_name()))
        # Changing the filter is a new list: it starts at the top.
        view.set_filter("preinstalled")
        wait_for(lambda: self.widgets(view.tabs[Tab.YOURS], self.Gtk.ScrolledWindow) == [] or
                 self.widgets(view.tabs[Tab.YOURS], self.Gtk.ScrolledWindow)[0].get_vadjustment().get_value() == 0)

    def test_refresh_measures_ram(self) -> None:
        view = self.view()
        view.refresh()
        self.assertEqual([{"ram": True, "updates": "local"}], self.store.loads)

    def test_a_new_scan_redraws_the_list(self) -> None:
        view = self.view()
        before = len(self.names(view, Tab.YOURS, "windows"))
        self.store.inventory = replace(self.store.inventory, entries=[
            e for e in self.store.inventory.entries if e.name != "Zalo"])
        self.store.change()
        self.assertEqual(before - 1, len(self.names(view, Tab.YOURS, "windows")))

    def test_running_filter_uses_unit_states_and_memory(self) -> None:
        store = FakeStore()
        store.inventory = replace(store.inventory, entries=[replace(e, ram_bytes=5_000_000) if e.name == "Zalo"
                                                            else e for e in store.inventory.entries])
        view = self.view(store)
        view.set_filter("running")
        found = {row.entry.name for rows in view.section_rows(Tab.YOURS).values() for row in rows}
        # nginx has a running service; Zalo has a measured memory use; git and Firefox run nothing.
        self.assertLessEqual({NGINX, "Zalo", "Kết nối SSH", "Hỗ trợ máy ảo QEMU"}, found)
        self.assertFalse({GIT, "Firefox"} & found)

    def test_autostart_filter_uses_the_enabled_autostart_files(self) -> None:
        view = self.view()
        view.set_filter("autostart")
        found = {row.entry.name for rows in view.section_rows(Tab.YOURS).values() for row in rows}
        # Both tabs, the apps that start at login as the Startup apps page counts them (owner 12/12): not the parts of
        # the system that Linux Mint's Startup Applications shows with a switch (Bluetooth icon, tray, SSH agent,
        # Update Manager, System Reports, print queue, NVIDIA Prime), nor the NoDisplay files (Notes, Warpinator: their
        # own setting decides). The Welcome Screen is an app a person may switch off (owner check 13/12).
        self.assertEqual({"Flameshot", "Màn hình Chào mừng"}, found)
        self.assertEqual(found, {row.entry.name for rows in view.section_rows(Tab.SYSTEM).values() for row in rows})

    def test_running_now_lists_both_tabs_by_memory_and_only_sorts(self) -> None:
        view = self.view()
        view.set_mode("running")
        self.assertEqual(("running", "ram", "Running now"), (view.filter_key, view.sort_key, view.title.get_title()))
        self.assertEqual(1, view.filter_button.get_menu_model().get_n_items())   # Sort by only
        view.set_mode("system")
        self.assertEqual(("all", "name", "system"), (view.filter_key, view.sort_key, view.pages.get_visible_child_name()))
        self.assertEqual(2, view.filter_button.get_menu_model().get_n_items())

    def test_running_now_does_not_say_running_on_each_row(self) -> None:
        def texts_of(widget):
            found = [widget.get_label()] if isinstance(widget, self.Gtk.Label) else []
            child = widget.get_first_child()
            while child is not None:
                found += texts_of(child)
                child = child.get_next_sibling()
            return found

        def nginx_texts(view, tab):
            rows = [row for rows in view.section_rows(tab).values() for row in rows if row.entry.name == NGINX]
            return " ".join(texts_of(rows[0]))

        view = self.view()
        self.assertIn("Running.", nginx_texts(view, Tab.YOURS))
        view.set_mode("running")
        self.assertNotIn("Running.", nginx_texts(view, Tab.YOURS))

    def test_filter_menu_has_every_filter_and_sort(self) -> None:
        view = self.view()
        labels = view.menu_labels()
        # Starts at login and Running have pages of their own in the sidebar.
        self.assertEqual(["All", "Installed by you", "Included with CaramOS", "Updates available"], labels["filter"])
        self.assertEqual(["Name", "Disk space", "RAM in use"], labels["sort"])


@NEEDS_DISPLAY
class WindowInstalledTests(GtkCase):
    """The window's side: the section is built when first opened, scans with the memory each time it opens, and
    tells the list about jobs."""

    @classmethod
    def setUpClass(cls) -> None:
        super().setUpClass()
        from gi.repository import Adw, Gio

        cls.application = Adw.Application(application_id=f"net.vietnamlinuxfamily.CaramOSAppCenterInstalled{os.getpid()}",
                                          flags=Gio.ApplicationFlags.NON_UNIQUE)
        cls.application.register(None)

    def setUp(self) -> None:
        super().setUp()
        from caramos_app_center.catalog import load_catalog
        from caramos_app_center.ui import window as window_module

        home = tempfile.TemporaryDirectory()
        self.addCleanup(home.cleanup)
        for patcher in (patch.dict(os.environ, {"HOME": home.name}),
                        patch.object(window_module.MainWindow, "_detect_installed", lambda self: None),
                        patch.object(window_module.MainWindow, "_apps_api", lambda self: Mock()),
                        patch.object(window_module.MainWindow, "_count_help", lambda self: None),
                        patch.object(window_module.MainWindow, "_online", lambda self: True)):
            patcher.start()
            self.addCleanup(patcher.stop)
        data = ROOT / "usr/share/caramos-app-center"
        self.window = window_module.MainWindow(self.application, load_catalog(data / "catalog.json", data / "recipes"),
                                               first_run=False)
        self.addCleanup(self.window.destroy)
        self.loads: list[dict] = []
        self.window.inventory.load = lambda *, ram=False, updates="local": self.loads.append({"ram": ram})
        self.window.inventory.inventory = FakeStore().inventory

    def test_opening_the_section_scans_with_the_memory_every_time(self) -> None:
        self.assertIsNone(self.window.installed_view)
        self.window.show_section("installed")
        self.assertIs(self.window.installed_view, self.window.sections.get_visible_child())
        self.assertEqual([{"ram": True}], self.loads)
        self.window.show_section("suggest")
        self.window.show_section("installed")
        self.assertEqual([{"ram": True}, {"ram": True}], self.loads)

    def test_an_entry_job_that_updated_a_flatpak_scans_with_the_network(self) -> None:
        from caramos_app_center import rowmodel
        from caramos_app_center.model import Entry, Kind, Origin
        from caramos_app_center.ui.jobs import JobResult

        krita = Entry(id="flatpak:org.kde.krita", name="Krita", kind=Kind.APP, tab=Tab.YOURS, section="windows",
                      origin=Origin.FLATHUB, flatpak_id="org.kde.krita", flatpak_installation="system")
        modes: list[str] = []
        self.window.inventory.load = lambda *, ram=False, updates="local": modes.append(updates)
        self.window.present()
        self.addCleanup(self.window.hide)
        self.window._refresh_installed = lambda: None
        steps = [("flathub-update", ["org.kde.krita"])]
        done = JobResult(True, False, [], {}, [])
        self.window.entries._done(krita, "update", steps, done)
        self.window.entries._done(krita, "reinstall", [("flathub-reinstall", ["org.kde.krita"])], done)
        self.assertEqual(["network", "network"], modes)
        modes.clear()
        self.window.entries._show_failure = lambda *args: None
        self.window.entries._done(krita, "update", steps, JobResult(False, False, ["org.kde.krita"], {}, []))
        self.window.entries._done(krita, "update", steps, JobResult(False, True, [], {}, []))
        self.window.entries._done(krita, "remove", rowmodel.entry_steps(krita, "remove", apt_updates={}, plan=None),
                                  done)
        self.assertEqual(["local", "local", "local"], modes)

    def test_a_job_makes_the_buttons_wait(self) -> None:
        self.window.show_section("installed")
        view = self.window.installed_view
        row = next(r for r in view.section_rows(Tab.YOURS)["windows"] if r.entry.name == "Zalo")
        buttons = self.widgets(row, self.Gtk.Button)
        self.assertTrue(all(b.get_sensitive() for b in buttons))
        self.window.jobs.attach_external("Installing")
        self.assertTrue(all(not b.get_sensitive() for b in self.widgets(row, self.Gtk.Button)))
        self.window.jobs.release_external()
        self.assertTrue(all(b.get_sensitive() for b in self.widgets(row, self.Gtk.Button)))


if __name__ == "__main__":
    unittest.main()
