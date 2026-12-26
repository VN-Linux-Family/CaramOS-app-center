"""The page of an installed entry (ui/entry_detail.py), its dialogs (ui/dialogs.py) and what the window does with its
buttons (ui/entry_actions.py, which the window owns): service rows that offer only what the root helper allows, start-at-login switches, logs, and
removal that simulates first. Over the Cinnamon scan fixture, with fake unit details, a fake helper run and no command
on this computer. GTK tests skip without a display. Tests run without a .mo file, so they assert the English msgids."""

from __future__ import annotations

import os
import tempfile
import threading
from dataclasses import replace
from datetime import datetime
from types import SimpleNamespace
from unittest.mock import Mock, patch

from caramos_app_center import useractions
from caramos_app_center.inventory import parse_scan_output
from caramos_app_center.model import Entry, Kind, Origin, Tab, UpdateInfo
from caramos_app_center.protected import RemovalPlan
from caramos_app_center.useractions import UnitDetails
from test_installed_view import FIXTURE, NGINX, FakeStore
from test_search_view import CATALOG, DATA, NEEDS_DISPLAY, GtkCase, settle, wait_for

BLANK = UnitDetails("", "", None, "", "")
TODAY_9_02 = datetime.now().replace(hour=9, minute=2, second=0, microsecond=0)
VERSIONS = {"nginx": "1.24.0-2ubuntu7", "nginx-common": "1.24.0-2ubuntu7"}


def details(active: str, file_state: str, unit_id: str = "", result: str = "success") -> UnitDetails:
    sub = "running" if active == "active" else "dead"
    return UnitDetails(active, sub, TODAY_9_02 if active == "active" else None, result, file_state, unit_id)


def respond(dialog, response: str) -> None:
    """What a click on one of an Adw.AlertDialog's buttons does."""

    dialog.emit("response", response)
    dialog.force_close()


class PageCase(GtkCase):
    def setUp(self) -> None:
        super().setUp()
        from caramos_app_center.ui import entry_detail

        self.entry_detail = entry_detail
        home = tempfile.TemporaryDirectory()
        self.addCleanup(home.cleanup)
        self.units: dict[str, UnitDetails] = {}
        self.facts = entry_detail.Facts(None, dict(VERSIONS), None)
        for patcher in (patch.dict(os.environ, {"CARAMOS_APP_CENTER_DATA": str(DATA), "HOME": home.name}),
                        patch.object(useractions, "unit_details",
                                     lambda unit, scope, run=None: self.units.get(unit, BLANK)),
                        patch.object(entry_detail, "read_facts", lambda entry, home: self.facts)):
            patcher.start()
            self.addCleanup(patcher.stop)
        # Without animations a closed dialog is gone at once.
        settings = self.Gtk.Settings.get_default()
        animations = settings.get_property("gtk-enable-animations")
        settings.set_property("gtk-enable-animations", False)
        self.addCleanup(settings.set_property, "gtk-enable-animations", animations)
        self.store = FakeStore()


@NEEDS_DISPLAY
class EntryDetailPageTests(PageCase):
    def by_id(self, entry_id: str) -> Entry:
        return next(e for e in self.store.inventory.entries if e.id == entry_id)

    def page(self, entry_id: str, *, wait: bool = True):
        self.actions: list[str] = []
        self.services: list[tuple[str, str, str]] = []
        self.autostarts: list[tuple[str, bool]] = []
        self.logs: list[tuple[str, str]] = []
        page = self.entry_detail.EntryDetailPage(
            self.by_id(entry_id), inventory=self.store.inventory, on_action=self.actions.append,
            on_service=lambda verb, unit, scope: self.services.append((verb, unit, scope)),
            on_autostart=lambda item, enabled: self.autostarts.append((item.file_name, enabled)),
            on_logs=lambda unit, scope: self.logs.append((unit, scope)))
        self.window = self.Adw.Window(default_width=900, default_height=700)
        navigation = self.Adw.NavigationView()
        navigation.add(page)
        self.window.set_content(navigation)
        self.window.present()
        self.addCleanup(self.window.destroy)
        if wait:
            wait_for(lambda: page.units_read and page.facts_read)
        return page

    def switch(self, page, title: str):
        rows = [row for row in self.widgets(page, self.Adw.SwitchRow) if row.get_title() == title]
        return rows[0] if rows else None

    def dialog(self):
        """The dialog the page presented last (a closed one may stay a moment)."""

        seen = getattr(self, "_seen", None)
        wait_for(lambda: self.window.get_visible_dialog() not in (None, seen))
        self._seen = self.window.get_visible_dialog()
        return self._seen

    def test_service_section_for_nginx(self) -> None:
        self.units["nginx.service"] = details("active", "enabled", "nginx.service")
        page = self.page("deb:nginx", wait=False)
        # Until the computer is asked, the page offers nothing it may have to take back.
        self.assertNotIn("Stop", self.buttons(page))
        wait_for(lambda: page.units_read)
        labels = self.labels(page)
        for text in (NGINX, "Service", "Status", "Running since 9:02 today.", "Start with the computer",
                     "Logs", "Install details", "Details"):
            self.assertIn(text, labels)
        # Spec 7.6, ruling R60: the unit's name is only in Details.
        self.assertEqual([], [text for text in self.labels(page.service_slot) if "nginx.service" in text])
        buttons = self.buttons(page)
        for text in ("Reinstall", "Remove", "Stop", "Restart", "View logs"):
            self.assertIn(text, buttons)
        self.assertNotIn("Start", buttons)
        self.assertTrue(self.switch(page, "Start with the computer").get_active())
        self.click(page, "Restart")
        self.click(page, "Stop")   # nothing to warn about: no question
        self.click(page, "View logs")
        self.click(page, "Remove")
        self.assertEqual([("restart", "nginx.service", "system"), ("stop", "nginx.service", "system")],
                         self.services)
        self.assertEqual([("nginx.service", "system")], self.logs)
        self.assertEqual(["remove"], self.actions)
        self.switch(page, "Start with the computer").set_active(False)
        self.assertEqual(("disable", "nginx.service", "system"), self.services[-1])

    def test_locked_service_has_no_stop_and_no_switch(self) -> None:
        self.units.update({"NetworkManager.service": details("active", "enabled", "NetworkManager.service"),
                           "NetworkManager-wait-online.service": details("active", "enabled"),
                           "NetworkManager-dispatcher.service": details("inactive", "enabled")})
        page = self.page("deb:network-manager")
        buttons = self.buttons(page)
        self.assertNotIn("Stop", buttons)
        self.assertNotIn("Restart", buttons)
        self.assertEqual(1, buttons.count("Start"))   # the stopped one that is meant to run
        self.assertIsNone(self.switch(page, "Start with the computer"))
        self.assertIn("Needed by the system. The computer needs it to start and to work.", self.labels(page))
        self.assertNotIn("Remove", buttons)

    def test_an_entry_with_a_locked_unit_offers_neither_reinstall_nor_remove(self) -> None:
        # Ruling R64: accounts-daemon.service is on protected.json's lock list, so the scan locks its entry. Like any
        # locked entry (spec 7.4), its page has neither Reinstall nor Remove, only "Needed by the system".
        self.units["accounts-daemon.service"] = details("active", "enabled", "accounts-daemon.service")
        page = self.page("deb:accountsservice")
        buttons = self.buttons(page)
        self.assertNotIn("Remove", buttons)
        self.assertNotIn("Reinstall", buttons)
        self.assertIn("Needed by the system", self.labels(page))

    def test_a_dbus_alias_of_a_unit_does_not_lock_it(self) -> None:
        # bluetooth.service is also dbus-org.bluez.service (dbus-*), but the helper and the page look at the unit's own
        # name only, so Bluetooth can be stopped and switched off.
        self.units.update({"bluetooth.service": details("active", "enabled", "bluetooth.service"),
                           "obex.service": details("inactive", "disabled", "obex.service")})
        page = self.page("deb:bluez")
        self.assertIn("Stop", self.buttons(page))
        switches = [row.get_title() for row in self.widgets(page, self.Adw.SwitchRow)]
        self.assertEqual(["Start with the computer"] * 2, switches)
        self.assertNotIn("Needed by the system. The computer needs it to start and to work.", self.labels(page))

    def test_the_page_locks_by_the_name_asked_for_or_the_units_own_name(self) -> None:
        # The helper's rule (helper._service): the unit's own name (systemd's Id) or the name that was asked for.
        from types import SimpleNamespace

        from caramos_app_center.protected import load_protected

        page = SimpleNamespace(entry=SimpleNamespace(lock=""), _protected=load_protected(DATA / "protected.json"))
        lock = lambda unit, unit_id: self.entry_detail.EntryDetailPage._lock(page, unit, unit_id)  # noqa: E731
        self.assertEqual("", lock("bluetooth.service", "bluetooth.service"))
        self.assertEqual("core", lock("dbus-org.freedesktop.network1.service", "systemd-networkd.service"))
        self.assertEqual("core", lock("display-manager.service", "lightdm.service"))
        self.assertEqual("core", lock("wpa_supplicant.service", "wpa_supplicant.service"))
        self.assertEqual("core", lock("dbus.service", "dbus.service"))
        self.assertEqual("core", lock("dbus-broker.service", ""))
        self.assertEqual("", lock("nginx.service", ""))   # no Id read: the helper refuses it, the page adds no lock
        page._protected = None
        self.assertEqual(self.entry_detail.UNREADABLE, lock("nginx.service", "nginx.service"))

    def test_several_units_are_told_apart_without_their_unit_names(self) -> None:
        page = self.page("deb:anacron")
        shown = self.labels(page.service_slot)
        self.assertIn("anacron", shown)
        self.assertIn("anacron (schedule)", shown)
        self.assertNotIn("Status", shown)
        self.assertEqual([], [text for text in shown if ".service" in text or ".timer" in text])
        self.click(page, "View logs")
        self.assertEqual([("anacron.service", "system")], self.logs)

    def test_an_appimage_outside_the_home_folder_has_no_remove_button(self) -> None:
        # Ruling R61 on the page; the Details still show the file.
        path = os.path.join(os.environ["HOME"], "Apps", "Tool.AppImage")
        mine = Entry(id=f"appimage:{path}", name="Tool", kind=Kind.APP, tab=Tab.YOURS, section="windows",
                     origin=Origin.APPIMAGE, user_installed=True, appimage=path)
        other = replace(mine, id="appimage:/opt/Other.AppImage", name="Other", appimage="/opt/Other.AppImage")
        self.store.inventory = replace(self.store.inventory, entries=[*self.store.inventory.entries, mine, other])
        self.assertIn("Remove", self.buttons(self.page(mine.id)))
        page = self.page(other.id)
        self.assertNotIn("Remove", self.buttons(page))
        expander = next(row for row in self.widgets(page, self.Adw.ExpanderRow) if row.get_title() == "Details")
        self.assertIn("AppImage file: /opt/Other.AppImage", "\n".join(self.labels(expander)))

    def test_static_and_failed_units(self) -> None:
        self.units["qemu-guest-agent.service"] = details("active", "static")
        page = self.page("deb:qemu")
        buttons = self.buttons(page)
        for text in ("Stop", "Start", "Restart"):
            self.assertNotIn(text, buttons)
        self.assertIn("View logs", buttons)
        self.assertIn("The computer starts this service when it is needed.", self.labels(page))
        self.assertIsNone(self.switch(page, "Start with the computer"))
        # Ruling R63: a masked unit never starts, and its page says so (alsa-utils.service in the Cinnamon capture).
        self.units["alsa-utils.service"] = details("inactive", "masked", "alsa-utils.service")
        page = self.page("deb:alsa-utils")
        for text in ("Stop", "Start", "Restart"):
            self.assertNotIn(text, self.buttons(page))
        self.assertIn("This service is switched off for good on this computer.", self.labels(page))
        self.assertIsNone(self.switch(page, "Start with the computer"))
        self.units["casper-md5check.service"] = details("failed", "enabled", result="exit-code")
        self.units["casper.service"] = details("inactive", "enabled")
        page = self.page("deb:casper")
        labels = self.labels(page)
        self.assertIn("Failed.", labels)
        self.assertIn("It stopped with an error.", labels)
        failed = next(w for w in self.widgets(page, self.Gtk.Label) if w.get_label() == "Failed.")
        self.assertTrue(failed.has_css_class("error"))

    def test_details_from_the_scan_when_the_computer_does_not_answer(self) -> None:
        page = self.page("deb:nginx")   # systemctl gave nothing: the scan's state, and what it allows
        self.assertIn("Stop", self.buttons(page))
        self.assertTrue(any(text.startswith("Running since ") for text in self.labels(page)))

    def test_stopping_firewall_asks_first(self) -> None:
        self.units["ufw.service"] = details("active", "enabled", "ufw.service")
        page = self.page("deb:ufw")
        self.click(page, "Stop")
        dialog = self.dialog()
        self.assertEqual("This computer would have no firewall.", dialog.get_body())
        self.assertEqual([], self.services)
        respond(dialog, "cancel")
        self.assertEqual([], self.services)
        self.click(page, "Stop")
        respond(self.dialog(), "stop")
        self.assertEqual([("stop", "ufw.service", "system")], self.services)
        switch = self.switch(page, "Start with the computer")
        switch.set_active(False)
        dialog = self.dialog()
        self.assertEqual("This computer would have no firewall.", dialog.get_body())
        respond(dialog, "cancel")
        self.assertTrue(switch.get_active())   # put back, nothing asked of the helper
        self.assertEqual(1, len(self.services))
        switch.set_active(False)
        respond(self.dialog(), "disable")
        self.assertEqual(("disable", "ufw.service", "system"), self.services[-1])

    def test_autostart_switch_calls_back(self) -> None:
        page = self.page("deb:flameshot")
        self.assertIn("Starts at login", self.labels(page))
        switch = self.switch(page, "Flameshot")
        self.assertTrue(switch.get_active())
        self.assertTrue(switch.get_sensitive())
        switch.set_active(False)
        self.assertEqual([("flameshot.desktop", False)], self.autostarts)
        page = self.page("deb:network-manager-applet")
        locked = self.switch(page, "NetworkManager Applet")
        self.assertFalse(locked.get_sensitive())
        self.assertEqual("Needed by the system", locked.get_subtitle())

    def test_facts_your_data_and_details(self) -> None:
        self.facts = self.entry_detail.Facts(datetime(2026, 11, 20, 10, 0), {}, 120 * 1024**2)
        page = self.page("catalog:onlyoffice")
        labels = self.labels(page)
        for text in ("Source", "You installed it from the App Center catalog on 5/12/2026.", "Your data",
                     "About 120 MB.", "Last updated"):
            self.assertIn(text, labels)
        self.assertNotIn("Not updated yet.", labels)
        self.assertIn("Open", self.buttons(page))
        self.facts = self.entry_detail.Facts(None, dict(VERSIONS), None)
        page = self.page("deb:nginx")
        self.assertNotIn("Your data", self.labels(page))
        expander = next(row for row in self.widgets(page, self.Adw.ExpanderRow) if row.get_title() == "Details")
        self.assertFalse(expander.get_expanded())
        text = "\n".join(self.labels(expander))
        self.assertIn("Packages: nginx 1.24.0-2ubuntu7, nginx-common 1.24.0-2ubuntu7", text)
        self.assertIn("Units: nginx.service", text)

    def test_a_job_on_the_entry_shows_in_place_of_its_buttons(self) -> None:
        self.units["nginx.service"] = details("active", "enabled", "nginx.service")
        page = self.page("deb:nginx")
        page.set_job(busy=True, running=("remove", 45), unit="")
        self.assertIn("Removing… 45%", self.labels(page))
        self.assertNotIn("Remove", self.buttons(page))
        page.set_job(busy=True, running=None, unit="nginx.service")   # a service: a spinner where it was asked
        self.assertNotIn("Stop", self.buttons(page))
        self.assertTrue(any(spinner.get_spinning() for spinner in self.widgets(page, self.Gtk.Spinner)))
        page.set_job(busy=True, running=None, unit="")   # another entry's job: everything waits
        stop = next(b for b in self.widgets(page, self.Gtk.Button) if b.get_label() == "Stop")
        self.assertFalse(stop.get_sensitive())
        page.set_job(busy=False, running=None, unit="")
        stop = next(b for b in self.widgets(page, self.Gtk.Button) if b.get_label() == "Stop")
        self.assertTrue(stop.get_sensitive())
        self.assertIn("Remove", self.buttons(page))

    def test_the_switch_keeps_the_asked_position_while_its_job_runs(self) -> None:
        self.units["nginx.service"] = details("inactive", "disabled", "nginx.service")
        page = self.page("deb:nginx")
        self.switch(page, "Start with the computer").set_active(True)
        self.assertEqual([("enable", "nginx.service", "system")], self.services)
        page.set_job(busy=True, running=None, unit="nginx.service")   # the window started the job: a redraw
        switch = self.switch(page, "Start with the computer")
        self.assertTrue(switch.get_active())   # not back to off while the computer is asked
        self.assertFalse(switch.get_sensitive())
        self.units["nginx.service"] = details("inactive", "enabled", "nginx.service")
        page.set_job(busy=False, running=None, unit="")
        wait_for(lambda: self.switch(page, "Start with the computer").get_sensitive())
        self.assertTrue(self.switch(page, "Start with the computer").get_active())
        # It did not work: once the job ends and the computer is read again, the switch shows how it really is.
        self.switch(page, "Start with the computer").set_active(False)
        page.set_job(busy=True, running=None, unit="nginx.service")
        self.assertFalse(self.switch(page, "Start with the computer").get_active())
        page.set_job(busy=False, running=None, unit="")
        wait_for(lambda: self.switch(page, "Start with the computer").get_sensitive())
        settle(0.2)
        self.assertTrue(self.switch(page, "Start with the computer").get_active())


@NEEDS_DISPLAY
class DialogTests(PageCase):
    def window_with(self):
        window = self.Adw.Window(default_width=800, default_height=600)
        window.present()
        self.addCleanup(window.destroy)
        return window

    def test_confirm_removal_and_refusal(self) -> None:
        from caramos_app_center.rowmodel import DialogText
        from caramos_app_center.ui import dialogs

        window = self.window_with()
        yes = []
        dialog = dialogs.confirm_removal(window, DialogText("Remove nginx?", ["One.", "Two."], "Packages: nginx",
                                                            True), lambda: yes.append(True))
        self.assertEqual("Remove nginx?", dialog.get_heading())
        self.assertEqual("One.\nTwo.", dialog.get_body())
        self.assertEqual(["Cancel", "Remove"], [dialog.get_response_label(r) for r in ("cancel", "remove")])
        self.assertEqual(self.Adw.ResponseAppearance.DESTRUCTIVE, dialog.get_response_appearance("remove"))
        self.assertIn("Packages: nginx", self.labels(dialog))
        respond(dialog, "cancel")
        self.assertEqual([], yes)
        dialog = dialogs.confirm_removal(window, DialogText("Remove nginx?", ["One."], "", True),
                                         lambda: yes.append(True))
        respond(dialog, "remove")
        self.assertEqual([True], yes)
        refusal = dialogs.confirm_removal(window, DialogText("nginx cannot be removed", ["No."], "", False),
                                          lambda: yes.append(True))
        self.assertFalse(refusal.has_response("remove"))
        self.assertEqual("OK", refusal.get_response_label("ok"))
        respond(refusal, "ok")
        self.assertEqual([True], yes)

    def test_logs_dialog(self) -> None:
        from caramos_app_center.ui import dialogs

        window = self.window_with()
        lines = ["2026-12-05T08:00:00+07:00 caramos nginx[1]: started", "2026-12-05T08:00:01+07:00 caramos ok"]
        dialog = dialogs.show_logs(window, "Logs of nginx", lines, on_as_admin=None)
        self.assertIn("\n".join(lines), dialog.text)
        self.assertIn("Copy", self.buttons(dialog))
        self.assertNotIn("View as administrator", self.buttons(dialog))
        self.click(dialog, "Copy")
        dialog.force_close()
        asked = []
        dialog = dialogs.show_logs(window, "Logs of nginx", [], on_as_admin=lambda: asked.append(True),
                                   readable=False)
        self.assertIn("Your account cannot read these logs.", self.labels(dialog))
        self.click(dialog, "View as administrator")
        self.assertEqual([True], asked)


@NEEDS_DISPLAY
class WindowEntryTests(PageCase):
    application = None

    @classmethod
    def setUpClass(cls) -> None:
        super().setUpClass()
        from gi.repository import Gio

        if WindowEntryTests.application is None:
            WindowEntryTests.application = cls.Adw.Application(
                application_id=f"net.vietnamlinuxfamily.CaramOSAppCenterEntry{os.getpid()}",
                flags=Gio.ApplicationFlags.NON_UNIQUE)
            WindowEntryTests.application.register(None)

    def setUp(self) -> None:
        super().setUp()
        from caramos_app_center.ui import entry_actions, window as window_module
        from test_window_shell import Runs

        self.window_module = window_module
        self.entry_actions = entry_actions
        for patcher in (patch.object(window_module.MainWindow, "_detect_installed", lambda self: None),
        patch.object(window_module.MainWindow, "_apps_api", lambda self: Mock()),
        patch.object(window_module.MainWindow, "_count_help", lambda self: None),
                        patch.object(window_module.MainWindow, "_online", lambda self: True),
                        patch.object(window_module.MainWindow, "_refresh_installed", lambda self: None)):
            patcher.start()
            self.addCleanup(patcher.stop)
        window = window_module.MainWindow(self.application, CATALOG, first_run=False)
        self.addCleanup(window.destroy)
        window.scan_started = True   # no scan of this computer
        self.loads: list[dict] = []
        window.inventory.load = lambda **kwargs: self.loads.append(kwargs)
        window.inventory.inventory, window.inventory.updates, window.inventory.history = \
            parse_scan_output(FIXTURE.read_text(encoding="utf-8"))
        self.toasts: list[str] = []
        window.toasts.add_toast = lambda toast: self.toasts.append(toast.get_title())
        self.runs = Runs()
        window.jobs.run_factory = self.runs
        window.present()
        window.show_section("installed")
        self.window = window

    def entry(self, entry_id: str) -> Entry:
        return next(e for e in self.window.inventory.inventory.entries if e.id == entry_id)

    def dialog(self, old=None):
        wait_for(lambda: self.window.get_visible_dialog() not in (None, old))
        return self.window.get_visible_dialog()

    def finish(self, run, *events: dict, code: int = 0) -> None:
        for event in events:
            run.on_event(event)
        run.on_exit(code, False)

    def test_removal_simulates_asks_then_runs_exactly_the_plan(self) -> None:
        plans = []

        def plan(actions, entry, method):
            plans.append((entry.id, method))
            return RemovalPlan(("nginx", "nginx-common"), ("nginx", "nginx-common"), ("libnginx-mod-http-geoip2",),
                               (), "")

        with patch.object(self.entry_actions.EntryActions, "removal_plan", plan):
            self.window.entries.action(self.entry("deb:nginx"), "remove")
            self.assertTrue(self.window.jobs.busy)   # checking: no other job meanwhile
            self.assertEqual(("deb:nginx", "check-removal", None),
                             self.window.entries.row_running(self.window.jobs.state))
            dialog = self.dialog()
        self.assertEqual([("deb:nginx", "")], plans)
        self.assertEqual(f"Remove {NGINX}?", dialog.get_heading())
        body = dialog.get_body()
        self.assertIn(f"{NGINX} is running and will stop when you remove it.", body)
        self.assertIn(f"Also removed: 2 parts that only {NGINX} uses.", body)
        self.assertNotIn("libnginx-mod-http-geoip2", body)   # package names only in Details (final review F4)
        self.assertEqual([], self.runs)
        respond(dialog, "remove")
        self.assertEqual([("pkg-remove", ["libnginx-mod-http-geoip2", "nginx", "nginx-common"])],
                         [(run.action, run.ids) for run in self.runs])
        self.assertEqual(("deb:nginx",), self.window.jobs.state.entry_ids)
        self.finish(self.runs[0], {"event": "start", "id": "packages", "index": 1, "total": 1},
                    *({"event": "done", "id": name, "ok": True}
                      for name in ("libnginx-mod-http-geoip2", "nginx", "nginx-common")))
        self.assertEqual([f"Removed {NGINX}."], self.toasts)
        self.assertIn({"ram": False, "updates": "local"}, self.loads)

    def test_the_store_page_of_a_program_that_came_with_the_system_removes_it(self) -> None:
        # Seen on 26/12/2026: Remove on Flameshot's page in Find apps only opened its page in Installed; Remove there
        # showed grey buttons for seconds, as if nothing had happened.
        plan = RemovalPlan(("flameshot",), ("flameshot",), (), (), "")
        go = threading.Event()
        self.addCleanup(go.set)
        self.window.search_view = Mock()
        self.window.search_view.installed_elsewhere = lambda site: True
        site = SimpleNamespace(apt_package="", flatpak_id="org.flameshot.Flameshot", slug="flameshot",
                               app_center_id="", name="Flameshot", short_desc="", website_url="")
        with patch.object(self.entry_actions.EntryActions, "removal_plan",
                          lambda actions, entry, method: (go.wait(10), plan)[1]):
            self.window._site_app_action(site, "remove")
            page = self.window.entries.entry_page()
            self.assertEqual("deb:flameshot", page.entry.id)
            self.assertIn("Checking…", self.labels(page))
            self.assertNotIn("Remove", self.buttons(page))
            go.set()
            dialog = self.dialog()
        self.assertEqual("Remove Flameshot?", dialog.get_heading())
        self.assertNotIn("Checking…", self.labels(page))
        respond(dialog, "remove")
        self.assertEqual([("pkg-remove", ["flameshot"])], [(run.action, run.ids) for run in self.runs])

    def test_the_store_page_asks_nothing_about_what_cannot_be_removed(self) -> None:
        flameshot = self.entry("deb:flameshot")
        site = SimpleNamespace(apt_package="", flatpak_id="org.flameshot.Flameshot", slug="flameshot",
                               app_center_id="", name="Flameshot", short_desc="", website_url="")
        self.window.search_view = Mock()
        self.window.search_view.installed_elsewhere = lambda site: True
        # Locked, and a launcher of files that no package, Flatpak or AppImage of this account owns.
        for kept in (replace(flameshot, lock="caramos"), replace(flameshot, packages=(), catalog_id="")):
            inventory = replace(self.window.inventory.inventory, entries=type(self.window.inventory.inventory.entries)([kept]))
            with patch.object(self.window.inventory, "inventory", inventory), \
                    patch.object(self.window.entries, "action") as action:
                self.window._site_app_action(site, "remove")
            action.assert_not_called()

    def test_the_store_page_never_answers_a_click_with_nothing(self) -> None:
        self.window.search_view = Mock()
        self.window.search_view.installed_elsewhere = lambda site: True
        site = SimpleNamespace(apt_package="", flatpak_id="org.example.Unknown", slug="unknown", app_center_id="",
                               name="Unknown", short_desc="", website_url="")
        self.window._site_app_action(site, "remove")
        self.assertEqual("installed", self.window.section)

    def test_a_refused_removal_runs_nothing(self) -> None:
        refused = RemovalPlan(("ufw",), (), (), (), "simulation-failed")
        with patch.object(self.entry_actions.EntryActions, "removal_plan", lambda actions, entry, method: refused):
            self.window.entries.action(self.entry("deb:ufw"), "remove")
            dialog = self.dialog()
        self.assertFalse(dialog.has_response("remove"))
        respond(dialog, "ok")
        self.assertEqual([], self.runs)
        self.assertFalse(self.window.jobs.busy)

    def test_a_failure_explains_the_code_and_offers_help(self) -> None:
        from caramos_app_center import problem

        asked = []
        self.window._ask_for_help = lambda action, results, **kwargs: asked.append((action, results, kwargs))
        error = "the installed version can no longer be downloaded"
        old = None
        for helped in (True, False):   # Ask for help only where Feedback & Help takes the log (problem.help_available)
            with self.subTest(helped=helped), patch.object(problem, "help_available", lambda: helped):
                self.runs.clear()
                self.window.entries.action(self.entry("deb:nginx"), "reinstall")
                self.assertEqual([("pkg-reinstall", ["nginx", "nginx-common"])],
                                 [(r.action, r.ids) for r in self.runs])
                self.assertEqual(f"Reinstalling {NGINX}", self.window.sidebar.job_title.get_label())
                self.finish(self.runs[0], {"event": "start", "id": "packages", "index": 1, "total": 1},
                            {"event": "done", "id": "nginx", "ok": False, "error": error,
                             "code": "reinstall-unavailable"},
                            {"event": "done", "id": "nginx-common", "ok": True}, code=1)
                dialog = old = self.dialog(old)
                self.assertEqual(f"{NGINX} was not reinstalled", dialog.get_heading())
                self.assertEqual("The installed version can no longer be downloaded, so it cannot be reinstalled.",
                                 dialog.get_body())
                self.assertNotIn(error, dialog.get_body())
                self.assertIn(error, "\n".join(self.labels(dialog)))   # under Details
                self.assertEqual(helped, dialog.has_response("help"))
                respond(dialog, "help" if helped else "close")
                settle(0.2)
        self.assertEqual([], self.toasts)
        (action, results, kwargs), = asked   # the one Ask for help: the entry stands in as the app that failed
        self.assertEqual(("reinstall", {"deb:nginx": (False, f"nginx: {error}")}), (action, results))
        self.assertEqual(["deb:nginx"], [app.id for app in kwargs["apps"]])

    def test_a_failure_is_reported_with_its_log_and_the_log_is_kept(self) -> None:
        from caramos_app_center import app_logs, problem

        cache = tempfile.TemporaryDirectory()
        self.addCleanup(cache.cleanup)
        env = patch.dict(os.environ, {"XDG_CACHE_HOME": cache.name})
        env.start()
        self.addCleanup(env.stop)
        reported = []
        self.window.report_app = lambda subject, **failure: reported.append((subject, failure))
        with patch.object(problem, "help_available", lambda: False):
            self.window.entries.action(self.entry("deb:nginx"), "reinstall")
            self.finish(self.runs[0], {"event": "log", "line": "dpkg: error processing package nginx"},
                        {"event": "done", "id": "nginx", "ok": False, "error": "broken", "code": "broken-packages"},
                        code=1)
            dialog = self.dialog()
            self.assertEqual("Report to the CaramOS team", dialog.get_response_label("report"))
            respond(dialog, "report")
        (subject, failure), = reported
        self.assertEqual(("nginx", "install", "install"), (subject.app_id, failure["kind"], failure["action"]))
        self.assertIn("dpkg: error processing package nginx", failure["lines"])
        run = app_logs.latest(("nginx",))
        self.assertEqual(("install", False), (run.action, run.ok))
        self.assertIn("dpkg: error processing package nginx", run.lines)

    def test_the_entry_page_reports_the_entry(self) -> None:
        reported = []
        self.window.report_app = lambda subject, **failure: reported.append((subject, failure))
        self.window.entries.open_entry(self.entry("deb:nginx"))
        page = self.window.entries.entry_page()
        self.click(page, "Report this app")
        self.assertEqual([("nginx", {})], [(s.app_id, f) for s, f in reported])

    def test_user_level_actions_run_outside_the_helper(self) -> None:
        krita = replace(self.entry("catalog:onlyoffice"), id="flatpak:org.kde.krita", name="Krita", catalog_id="",
                        flatpak_id="org.kde.krita", flatpak_installation="user",
                        update=UpdateInfo("5.2.6", "5.2.9", 0, "flatpak"))
        calls = []

        def flatpak_user(verb, app_id, run=None):
            calls.append((verb, app_id, self.window.jobs.busy, self.window.jobs.state.title))
            return True

        with patch.object(useractions, "flatpak_user", flatpak_user):
            self.window.entries.action(krita, "update")
            wait_for(lambda: calls and not self.window.jobs.busy)
        self.assertEqual([("update", "org.kde.krita", True, "Updating Krita")], calls)
        self.assertEqual([], self.runs)
        self.assertEqual(["Updated Krita."], self.toasts)
        # A Flatpak was updated: the remote is asked again, so the cached "new version" row does not stay (R1).
        self.assertIn({"ram": False, "updates": "network"}, self.loads)
        self.assertNotIn({"ram": False, "updates": "local"}, self.loads)

    def test_update_with_nothing_newer_says_it_is_up_to_date(self) -> None:
        # The newer version came meanwhile (the computer updated itself): no job, a toast that says so, a new scan.
        git = self.entry("deb:git")
        self.window.entries.action(git, "update")
        self.assertEqual([], self.runs)
        self.assertEqual([f"{git.name} is already up to date."], self.toasts)
        self.assertIn({"ram": False, "updates": "local"}, self.loads)

    def test_service_buttons_run_a_quiet_job_and_the_page_reads_again(self) -> None:
        self.units["nginx.service"] = details("active", "enabled", "nginx.service")
        self.window.entries.open_entry(self.entry("deb:nginx"))
        page = self.window.installed_view.navigation.get_visible_page()
        wait_for(lambda: page.units_read)
        self.click(page, "Stop")
        self.assertEqual([("service", ["stop", "nginx.service"])], [(r.action, r.ids) for r in self.runs])
        self.assertTrue(self.window.jobs.state.quiet)
        self.assertFalse(self.window.sidebar.job_button.get_visible())
        self.units["nginx.service"] = details("inactive", "enabled", "nginx.service")
        self.finish(self.runs[0], {"event": "done", "id": "nginx.service", "ok": True})
        wait_for(lambda: "Start" in self.buttons(page))
        self.assertIn("Stopped.", self.labels(page))
        self.assertEqual([], self.toasts)

    def test_clicking_the_job_bar_opens_the_entry(self) -> None:
        self.window.entries.action(self.entry("deb:nginx"), "reinstall")
        self.window.show_section("suggest")
        self.window.sidebar.job_button.emit("clicked")
        self.assertEqual("installed", self.window.section)
        page = self.window.installed_view.navigation.get_visible_page()
        self.assertEqual("deb:nginx", getattr(page, "entry", None) and page.entry.id)
        self.finish(self.runs[0], {"event": "done", "id": "nginx", "ok": True},
                    {"event": "done", "id": "nginx-common", "ok": True})
        self.assertEqual([f"Reinstalled {NGINX}."], self.toasts)

    def test_back_from_an_entry_opened_in_history_goes_back_to_history(self) -> None:
        # 11/12: History opened the app's page in Installed, and its back button stayed in Installed.
        self.window.show_section("history")
        self.window._open_entry_page(self.entry("deb:nginx"))
        self.assertEqual("installed", self.window.section)
        navigation = self.window.installed_view.navigation
        self.assertEqual("deb:nginx", getattr(navigation.get_visible_page(), "entry", None).id)
        navigation.pop()
        self.assertEqual("history", self.window.section)
        # Opened from Installed itself, back stays there; another section chosen meanwhile forgets History.
        self.window.show_section("installed")
        self.window._open_entry_page(self.entry("deb:nginx"))
        navigation.pop()
        self.assertEqual("installed", self.window.section)
        self.window.show_section("history")
        self.window._open_entry_page(self.entry("deb:nginx"))
        self.window.show_section("updates")
        self.assertEqual("updates", self.window.section)
        self.assertEqual("", self.window.back_section)

    def test_logs_unreadable_offers_the_administrator_view(self) -> None:
        with patch.object(useractions, "read_journal", lambda unit, scope, run=None: ([], False)):
            self.window.entries.logs(self.entry("deb:nginx"), "nginx.service", "system")
            dialog = self.dialog()
        self.assertEqual(f"Logs of {NGINX}", dialog.get_title())   # ruling R60: the entry's name, not the unit's
        self.assertIn("View as administrator", self.buttons(dialog))
        self.click(dialog, "View as administrator")
        self.assertEqual([("service-log", ["nginx.service"])], [(r.action, r.ids) for r in self.runs])
        self.assertTrue(self.window.jobs.state.quiet)
        line = "2026-12-05T08:00:00+07:00 caramos nginx[1]: started"
        self.finish(self.runs[0], {"event": "start", "id": "nginx.service", "index": 1, "total": 1},
                    {"event": "log", "id": "nginx.service", "line": line},
                    {"event": "done", "id": "nginx.service", "ok": True})
        shown = self.dialog(dialog)
        self.assertEqual(f"Logs of {NGINX}", shown.get_title())
        self.assertIn(line, shown.text)
        self.assertNotIn("View as administrator", self.buttons(shown))
        shown.force_close()
        settle(0.2)
        # A user service: no administrator view, whatever the answer.
        with patch.object(useractions, "read_journal", lambda unit, scope, run=None: ([], False)):
            self.window.entries.logs(self.entry("deb:pipewire"), "pipewire.service", "user")
            user = self.dialog(shown)
        self.assertNotIn("View as administrator", self.buttons(user))
        self.assertEqual("Logs of Âm thanh: pipewire", user.get_title())   # one of its three units

    def test_the_removal_plan_gets_the_helpers_lock_rule(self) -> None:
        # Ruling R62 (tested without GTK in test_entry_actions.RemovalPlanTest): the window hands the plan this
        # computer's kernel and the App Center's protected.json; `make run` asks for the fake plan through the fake
        # helper (useractions.FAKE_ENV). The fake inventory alone does not (final review F14).
        from caramos_app_center import rowmodel
        from caramos_app_center.inventory import FAKE_ENV as FAKE_INVENTORY
        from caramos_app_center.useractions import FAKE_ENV

        calls = []
        with patch.object(rowmodel, "entry_removal_plan", lambda entry, method, **kwargs: calls.append(
                (entry.id, method, kwargs)) or RemovalPlan((), (), (), (), "")):
            for env in ({FAKE_ENV: ""}, {FAKE_ENV: "", FAKE_INVENTORY: "/x/scan.json"}, {FAKE_ENV: "1"}):
                with patch.dict(os.environ, env):
                    self.window.entries.removal_plan(self.entry("deb:nginx"), "apt")
        self.assertEqual([("deb:nginx", "apt", {"fake": fake, "rules_file": DATA / "protected.json",
                                                "running_kernel": os.uname().release})
                          for fake in (False, False, True)], calls)

    def test_a_new_scan_redraws_the_open_page_in_place_and_a_removed_entry_closes_it(self) -> None:
        self.window.entries.open_entry(self.entry("deb:nginx"))
        navigation = self.window.installed_view.navigation
        first = navigation.get_visible_page()
        store = self.window.inventory
        store.inventory = replace(store.inventory, entries=[replace(e, version="1.26.0-1") if e.id == "deb:nginx"
                                                            else e for e in store.inventory.entries])
        store._notify()
        second = navigation.get_visible_page()
        self.assertIs(first, second)   # drawn in place: the page keeps where it is scrolled to
        self.assertEqual("1.26.0-1", second.entry.version)
        self.assertIs(store.inventory, second.inventory)
        store.inventory = replace(store.inventory, entries=[e for e in store.inventory.entries
                                                            if e.id != "deb:nginx"])
        store._notify()
        wait_for(lambda: navigation.get_visible_page() is self.window.installed_view.root_page)
