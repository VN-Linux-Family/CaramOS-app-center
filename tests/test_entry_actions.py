"""What the entry page asks the helper for, without GTK: the job steps of an action (rowmodel.entry_steps), what a
service's rows offer (rowmodel.service_controls, which must offer exactly what the root helper allows), the words of
a unit's state and of the Details part, the sentences of the helper's codes and the dialog after a failed job
(problem.py), and what a removal takes with it (rowmodel.entry_removal_plan). Tests run without a .mo file, so they
assert the English msgids."""

from __future__ import annotations

import os
import unittest
from dataclasses import replace
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import display_lock  # noqa: F401 - one test run at a time on this X server (display_lock.py)
from caramos_app_center import problem, rowmodel
from caramos_app_center.model import Entry, Kind, Origin, Tab, UpdateInfo
from caramos_app_center.protected import RemovalPlan


# A computer with caramos-ota older than 1.5.4.9 (no background system updates), whatever the test machine has; the
# tests of those updates set their own (system_updates.py).
_UNIT_DIRS = patch("caramos_app_center.system_updates.UNIT_DIRS", ())


def setUpModule() -> None:
    _UNIT_DIRS.start()


def tearDownModule() -> None:
    _UNIT_DIRS.stop()


PROTECTED_FILE = Path(__file__).resolve().parents[1] / "usr/share/caramos-app-center/protected.json"

try:
    import gi

    gi.require_version("Gtk", "4.0")
    gi.require_version("Adw", "1")
    TYPELIBS = True
except (ImportError, ValueError):
    TYPELIBS = False

NOW = datetime(2026, 12, 5, 15, 0)
APT = {"nginx-common": UpdateInfo("1.24.0-2ubuntu7", "1.26.0-1", 240_000, "apt"),
       "libc6": UpdateInfo("2.39-0ubuntu8.6", "2.39-0ubuntu8.7", 2_900_000, "apt")}


def entry(id: str, name: str, **kw) -> Entry:
    values = dict(kind=Kind.APP, tab=Tab.YOURS, section="windows", origin=Origin.DISTRO)
    values.update(kw)
    return Entry(id=id, name=name, **values)


NGINX = entry("deb:nginx", "nginx", kind=Kind.SERVICE, section="background", packages=("nginx", "nginx-common"),
              units=("nginx.service",), update=UpdateInfo("1.24.0", "1.26.0", 240_000, "apt"))
KRITA = entry("flatpak:org.kde.krita", "Krita", origin=Origin.FLATHUB, flatpak_id="org.kde.krita",
              flatpak_installation="system", update=UpdateInfo("5.2.6", "5.2.9", 0, "flatpak"))
KRITA_USER = entry("flatpak:org.kde.krita", "Krita", origin=Origin.FLATHUB, flatpak_id="org.kde.krita",
                   flatpak_installation="user", update=UpdateInfo("5.2.6", "5.2.9", 0, "flatpak"))
ZALO = entry("catalog:zalo-full", "Zalo", origin=Origin.CATALOG, catalog_id="zalo-full",
             appimage="/usr/local/bin/Zalo.AppImage", update=UpdateInfo("26.10.11", "26.11.20", 0, "zalo"))
CHROME = entry("catalog:google-chrome", "Google Chrome", origin=Origin.CATALOG, catalog_id="google-chrome",
               packages=("google-chrome-stable",))
VLC = entry("catalog:vlc", "VLC", origin=Origin.CATALOG, catalog_id="vlc", packages=("vlc", "vlc-bin"))
FIREFOX = entry("catalog:firefox", "Firefox", origin=Origin.PREINSTALLED, catalog_id="firefox",
                packages=("firefox", "firefox-locale-vi"))
OFFICE = entry("catalog:onlyoffice", "ONLYOFFICE", origin=Origin.CATALOG, catalog_id="onlyoffice",
               flatpak_id="org.onlyoffice.desktopeditors", flatpak_installation="system")
MINIMOUSE = entry("web:minimouse", "Minimouse", kind=Kind.WEB, section="web", origin=Origin.CATALOG,
                  catalog_id="minimouse")
APPIMAGE = entry("appimage:/home/an/Apps/Foo.AppImage", "Foo", origin=Origin.APPIMAGE,
                 appimage="/home/an/Apps/Foo.AppImage")


def plan(removed=("nginx", "nginx-common"), orphans=(), locked=(), error="") -> RemovalPlan:
    return RemovalPlan(("nginx", "nginx-common"), tuple(removed), tuple(orphans), tuple(locked), error)


class EntryStepsTest(unittest.TestCase):
    def steps(self, item: Entry, action: str, **kw):
        kw.setdefault("apt_updates", APT)
        kw.setdefault("plan", None)
        return rowmodel.entry_steps(item, action, **kw)

    def test_entry_steps_update_apt_flatpak_zalo(self) -> None:
        # Only the packages of the entry that have a newer version.
        self.assertEqual([("pkg-upgrade", ["nginx-common"])], self.steps(NGINX, "update"))
        self.assertEqual([("flathub-update", ["org.kde.krita"])], self.steps(KRITA, "update"))
        self.assertEqual([("recipe-reinstall", ["zalo-full"])], self.steps(ZALO, "update", method="recipe"))
        # Nothing of the entry has a newer version any more: no job.
        self.assertEqual([], self.steps(NGINX, "update", apt_updates={}))

    def test_entry_steps_reinstall_kinds(self) -> None:
        self.assertEqual([("recipe-reinstall", ["google-chrome"])], self.steps(CHROME, "reinstall", method="recipe"))
        self.assertEqual([("recipe-reinstall", ["zalo-full"])], self.steps(ZALO, "reinstall", method="recipe"))
        self.assertEqual([("pkg-reinstall", ["vlc", "vlc-bin"])], self.steps(VLC, "reinstall", method="apt"))
        self.assertEqual([("pkg-reinstall", ["nginx", "nginx-common"])], self.steps(NGINX, "reinstall"))
        self.assertEqual([("pkg-reinstall", ["firefox", "firefox-locale-vi"])],
                         self.steps(FIREFOX, "reinstall", method="preinstalled"))
        self.assertEqual([("flathub-reinstall", ["org.kde.krita"])], self.steps(KRITA, "reinstall"))
        self.assertEqual([("flathub-reinstall", ["org.onlyoffice.desktopeditors"])],
                         self.steps(OFFICE, "reinstall", method="flatpak"))
        self.assertEqual([("install", ["minimouse"])], self.steps(MINIMOUSE, "reinstall", method="web"))

    def test_entry_steps_remove_uses_plan_list(self) -> None:
        found = plan(orphans=("libnginx-mod-http-geoip2",))
        # Exactly the simulation's list: the entry's packages, what goes with them, and the orphans they leave.
        self.assertEqual([("pkg-remove", ["libnginx-mod-http-geoip2", "nginx", "nginx-common"])],
                         self.steps(NGINX, "remove", plan=found))
        # The catalog removes its own apps; an apt or preinstalled one goes through the same simulated list.
        self.assertEqual([("remove", ["google-chrome"])], self.steps(CHROME, "remove", plan=found, method="recipe"))
        self.assertEqual([("remove", ["zalo-full"])], self.steps(ZALO, "remove", plan=found, method="recipe"))
        self.assertEqual([("remove", ["onlyoffice"])], self.steps(OFFICE, "remove", plan=found, method="flatpak"))
        self.assertEqual([("remove", ["minimouse"])], self.steps(MINIMOUSE, "remove", plan=found, method="web"))
        firefox = RemovalPlan(("firefox", "firefox-locale-vi"), ("firefox", "firefox-locale-vi"), (), (), "")
        self.assertEqual([("pkg-remove", ["firefox", "firefox-locale-vi"])],
                         self.steps(FIREFOX, "remove", plan=firefox, method="preinstalled"))
        self.assertEqual([("pkg-remove", ["libnginx-mod-http-geoip2", "nginx", "nginx-common"])],
                         self.steps(VLC, "remove", plan=found, method="apt"))
        self.assertEqual([("flathub-remove", ["org.kde.krita"])], self.steps(KRITA, "remove"))
        # Never removed blind: no plan, or one that refused, is no job.
        self.assertEqual([], self.steps(NGINX, "remove"))
        self.assertEqual([], self.steps(NGINX, "remove", plan=plan(error="simulation-failed")))
        self.assertEqual([], self.steps(NGINX, "remove", plan=plan(locked=(("nginx", "core"),), error="locked")))

    def test_entry_steps_user_scope_strings(self) -> None:
        self.assertEqual([("service", ["stop", "nginx.service"])],
                         self.steps(NGINX, "stop", unit="nginx.service", scope="system"))
        self.assertEqual([("service", ["enable", "nginx.service"])], self.steps(NGINX, "enable", unit="nginx.service"))
        self.assertEqual("user-service", self.steps(NGINX, "restart", unit="pipewire.service", scope="user"))
        for action in ("update", "reinstall", "remove"):
            with self.subTest(action=action):
                self.assertEqual("user-flatpak", self.steps(KRITA_USER, action))
        self.assertEqual("user-appimage", self.steps(APPIMAGE, "remove"))

    def test_unknown_action_is_an_error(self) -> None:
        with self.assertRaises(ValueError):
            self.steps(NGINX, "purge")


class ServiceControlsTest(unittest.TestCase):
    def test_unlocked_unit_by_state(self) -> None:
        running = rowmodel.service_controls("active", "enabled", "")
        self.assertEqual((("stop", "restart"), True, True, "", False),
                         (running.buttons, running.switch, running.switch_on, running.note, running.locked))
        stopped = rowmodel.service_controls("inactive", "disabled", "")
        self.assertEqual((("start",), True, False), (stopped.buttons, stopped.switch, stopped.switch_on))
        failed = rowmodel.service_controls("failed", "enabled", "")
        self.assertEqual((("start",), True, True), (failed.buttons, failed.switch, failed.switch_on))

    def test_the_switch_only_where_disable_turns_it_off(self) -> None:
        # Ruling R63: `systemctl disable` changes neither "indirect" (pcscd.service: [Install] only Also=pcscd.socket)
        # nor "enabled-runtime", so a switch there would flip back on after the next read. Start, Stop and Restart stay.
        for file_state in ("indirect", "enabled-runtime"):
            for active, buttons in (("active", ("stop", "restart")), ("inactive", ("start",))):
                with self.subTest(file_state=file_state, active=active):
                    found = rowmodel.service_controls(active, file_state, "")
                    self.assertEqual((buttons, False, "", False),
                                     (found.buttons, found.switch, found.note, found.locked))
        for file_state, on in (("enabled", True), ("disabled", False)):
            with self.subTest(file_state=file_state):
                found = rowmodel.service_controls("inactive", file_state, "")
                self.assertEqual((("start",), True, on), (found.buttons, found.switch, found.switch_on))

    def test_a_unit_the_person_cannot_change_says_why(self) -> None:
        # Ruling R63: status only, no buttons and no switch, and a sentence for each kind of file state.
        sentences = {"The computer starts this service when it is needed.": ("static", "generated", "transient"),
                     "This service is switched off for good on this computer.": ("masked", "masked-runtime"),
                     "The computer cannot read this service's settings.": ("bad", "", "alias", "linked",
                                                                            "something-new")}
        for sentence, file_states in sentences.items():
            for file_state in file_states:
                for active in ("active", "inactive", "failed"):
                    with self.subTest(file_state=file_state, active=active):
                        found = rowmodel.service_controls(active, file_state, "")
                        self.assertEqual(((), False, sentence, False),
                                         (found.buttons, found.switch, found.note, found.locked))

    def test_a_locked_unit_only_starts_when_it_is_meant_to_run(self) -> None:
        running = rowmodel.service_controls("active", "enabled", "core")
        self.assertEqual(((), False, True), (running.buttons, running.switch, running.locked))
        self.assertEqual("Needed by the system. The computer needs it to start and to work.", running.note)
        self.assertEqual(("start",), rowmodel.service_controls("inactive", "enabled", "core").buttons)
        self.assertEqual(("start",), rowmodel.service_controls("failed", "indirect", "service").buttons)
        self.assertEqual((), rowmodel.service_controls("inactive", "disabled", "core").buttons)
        self.assertEqual((), rowmodel.service_controls("inactive", "static", "core").buttons)

    def test_controls_mirror_what_the_helper_allows(self) -> None:
        from caramos_app_center import helper_actions

        self.assertEqual(helper_actions.SERVICE_FILE_STATES, rowmodel.SERVICE_FILE_STATES)
        self.assertEqual(helper_actions.LOCKED_START_FILE_STATES, rowmodel.LOCKED_START_FILE_STATES)
        self.assertEqual(helper_actions.SERVICE_VERBS, rowmodel.SERVICE_VERBS)
        states = ("enabled", "enabled-runtime", "disabled", "indirect", "static", "masked", "masked-runtime",
                  "generated", "transient", "bad", "linked", "alias", "")
        for active in ("active", "reloading", "activating", "deactivating", "inactive", "failed", ""):
            running = active in ("active", "reloading", "activating")
            for file_state in states:
                for lock in ("", "core"):
                    found = rowmodel.service_controls(active, file_state, lock)
                    offered = set(found.buttons) | ({"enable", "disable"} if found.switch else set())
                    allowed = {verb for verb in helper_actions.SERVICE_VERBS
                               if helper_actions.service_allowed(verb, file_state, bool(lock))}
                    with self.subTest(active=active, file_state=file_state, lock=lock):
                        # Nothing the helper refuses, and everything it allows that fits the state, except the
                        # switch of a unit that `systemctl disable` leaves as it is (ruling R63).
                        self.assertLessEqual(offered, allowed)
                        fitting = {verb for verb in allowed if verb in {"enable", "disable"}
                                   and file_state in {"enabled", "disabled"}
                                   or verb in {"start", "stop", "restart"} and (verb == "start") != running}
                        self.assertEqual(fitting, offered)
                        self.assertEqual(found.switch, not lock and file_state in {"enabled", "disabled"})


class UnitWordsTest(unittest.TestCase):
    def test_unit_line(self) -> None:
        self.assertEqual(("Running since 9:02 today.", "success"),
                         rowmodel.unit_line("active", datetime(2026, 12, 5, 9, 2), NOW))
        self.assertEqual(("Running.", "success"), rowmodel.unit_line("activating", None, NOW))
        self.assertEqual(("Failed.", "error"), rowmodel.unit_line("failed", None, NOW))
        self.assertEqual(("Stopped.", "dim-label"), rowmodel.unit_line("inactive", datetime(2026, 12, 5, 9, 2), NOW))

    def test_data_fact(self) -> None:
        self.assertEqual(("Your data", "About 120 MB."), rowmodel.data_fact(120 * 1024**2))

    def test_details_lines(self) -> None:
        lines = rowmodel.details_lines(NGINX, {"nginx": "1.24.0-2ubuntu7", "nginx-common": "1.24.0-2ubuntu7"})
        self.assertEqual(["Packages: nginx 1.24.0-2ubuntu7, nginx-common 1.24.0-2ubuntu7", "Units: nginx.service"],
                         lines)
        zalo = rowmodel.details_lines(entry("catalog:zalo-full", "Zalo", appimage="/usr/local/bin/Zalo.AppImage",
                                            launchers=("zalo.desktop",)), {})
        self.assertEqual(["AppImage file: /usr/local/bin/Zalo.AppImage"], zalo)
        office = rowmodel.details_lines(entry("x", "X", flatpak_id="org.onlyoffice.desktopeditors",
                                              packages=("blueman",), autostart=("blueman.desktop",)), {})
        self.assertEqual(["Packages: blueman", "Flatpak: org.onlyoffice.desktopeditors",
                          "Autostart files: blueman.desktop"], office)

    def test_unit_titles_name_no_unit_of_a_one_unit_entry(self) -> None:
        # Spec 7.6 and ruling R60: unit names only in Details. The one unit of an entry is its "Status"; several are
        # told apart by their names without ".service" or ".timer", and a timer, which mostly has its service's name,
        # says that it is a schedule.
        self.assertEqual({"nginx.service": "Status"}, rowmodel.unit_titles(("nginx.service",)))
        self.assertEqual({"ssh-agent.service": "ssh-agent", "ssh.service": "ssh"},
                         rowmodel.unit_titles(("ssh-agent.service", "ssh.service")))
        self.assertEqual({"anacron.service": "anacron", "anacron.timer": "anacron (schedule)"},
                         rowmodel.unit_titles(("anacron.service", "anacron.timer")))
        self.assertEqual({}, rowmodel.unit_titles(()))

    def test_the_logs_title_names_the_entry(self) -> None:
        self.assertEqual("Logs of nginx", rowmodel.logs_title(NGINX, "nginx.service"))
        anacron = entry("deb:anacron", "Missed scheduled jobs", kind=Kind.SERVICE, section="background",
                        packages=("anacron",), units=("anacron.service", "anacron.timer"))
        self.assertEqual("Logs of Missed scheduled jobs: anacron (schedule)",
                         rowmodel.logs_title(anacron, "anacron.timer"))
        self.assertEqual("Logs of Missed scheduled jobs: anacron", rowmodel.logs_title(anacron, "anacron.service"))


class FailureTextTest(unittest.TestCase):
    CODES = ("locked", "changed", "simulation-failed", "would-remove", "not-installed", "no-upgrade",
             "not-available", "reinstall-unavailable", "unknown-unit", "refresh-errors")

    def test_every_code_of_the_new_verbs_has_a_sentence(self) -> None:
        sentences = set()
        for code in self.CODES:
            with self.subTest(code=code):
                event = {"event": "done", "id": "nginx", "ok": False, "error": "english words", "code": code}
                text = problem.failure_text(event)
                self.assertTrue(text)
                self.assertNotIn("english words", text)
                self.assertEqual(text, problem.explained_text(event))
                sentences.add(text)
        self.assertEqual(len(self.CODES), len(sentences))

    def test_without_a_known_code_only_the_helper_words_remain(self) -> None:
        event = {"event": "done", "id": "nginx.service", "ok": False, "error": "systemctl stop nginx.service failed"}
        self.assertEqual("", problem.explained_text(event))
        self.assertEqual("systemctl stop nginx.service failed", problem.failure_text(event))
        self.assertEqual("", problem.explained_text({"code": "something-new", "error": "x"}))
        # The older codes keep their sentences.
        self.assertIn("Another program is installing software", problem.explained_text({"code": "busy"}))


class FailureDialogTextTest(unittest.TestCase):
    """The dialog after an entry's job failed (problem.failure_dialog_text): the heading of its action, the helper's
    codes in plain words once each, its own English words only under Details, and how to get help."""

    @staticmethod
    def result(*events: dict, failed=None, logs=()) -> SimpleNamespace:
        """What the dialog reads of a JobResult (ui/jobs.py)."""

        found = {event["id"]: event for event in events}
        return SimpleNamespace(events=found, failed=list(found) if failed is None else list(failed), logs=list(logs))

    def test_the_heading_names_the_action(self) -> None:
        headings = {"update": "nginx was not updated", "reinstall": "nginx was not reinstalled",
                    "remove": "nginx was not removed", "start": "nginx did not start", "stop": "nginx did not stop",
                    "restart": "nginx did not restart", "enable": "nginx does not start with the computer yet",
                    "disable": "nginx still starts with the computer", "logs": "The logs of nginx could not be read"}
        for action, heading in headings.items():
            with self.subTest(action=action):
                self.assertEqual(heading, problem.failure_dialog_text(action, "nginx", self.result(), True).heading)

    def test_known_codes_in_plain_words_once_each(self) -> None:
        result = self.result({"id": "nginx", "code": "not-installed", "error": "nginx is not installed"},
                             {"id": "nginx-common", "code": "not-installed", "error": "nginx-common is not installed"},
                             {"id": "libnginx-mod-x", "code": "no-upgrade", "error": "refused"},
                             failed=["nginx", "nginx-common", "libnginx-mod-x", "packages"], logs=["E: x"])
        text = problem.failure_dialog_text("update", "nginx", result, True)
        self.assertEqual("It is not on this computer any more. The App Center does not update it: the Update "
                         "Manager, Driver Check or the Update Center does.", text.body)
        self.assertNotIn("not installed", text.body)
        # Under Details, each failed item with the helper's own words (its code when it gave none).
        self.assertEqual("nginx: nginx is not installed\nnginx-common: nginx-common is not installed\n"
                         "libnginx-mod-x: refused", text.details)
        coded = self.result({"id": "nginx.service", "code": "unknown-unit"})
        self.assertEqual("nginx.service: unknown-unit", problem.failure_dialog_text("stop", "nginx", coded,
                                                                                    True).details)

    def test_without_a_known_code_it_says_how_to_get_help(self) -> None:
        result = self.result({"id": "nginx.service", "error": "systemctl stop nginx.service failed"})
        helped = problem.failure_dialog_text("stop", "nginx", result, True)
        self.assertEqual("The App Center could not finish. Try again later. If it still fails, press Ask for help to "
                         "send VNLF what happened.", helped.body)
        self.assertEqual("nginx.service: systemctl stop nginx.service failed", helped.details)
        alone = problem.failure_dialog_text("stop", "nginx", result, False)
        self.assertEqual("The App Center could not finish. Try again later. If it still fails, send the details "
                         "below from Feedback & Help.", alone.body)

    def test_without_a_failed_item_the_end_of_the_log_is_the_details(self) -> None:
        logs = [f"line {number}" for number in range(1, 16)]
        text = problem.failure_dialog_text("reinstall", "nginx", self.result(failed=["nginx"], logs=logs), True)
        self.assertEqual(10, problem.FAILURE_LOG_LINES)
        self.assertEqual("\n".join(logs[-10:]), text.details)
        self.assertEqual("", problem.failure_dialog_text("reinstall", "nginx", self.result(), True).details)


class OfflineFailureTextTest(unittest.TestCase):
    """R8: an install, reinstall or update that failed while the computer is offline says so; the rest stays."""

    OFFLINE = ("The computer has no Internet connection, so the App Center could not do this. Connect to the "
               "Internet, then try again.")

    @staticmethod
    def result(*events: dict) -> SimpleNamespace:
        found = {event["id"]: event for event in events}
        return SimpleNamespace(events=found, failed=list(found), logs=["gnome-calculator: apt-get reinstall failed"])

    def test_the_offline_sentence_replaces_the_generic_one(self) -> None:
        failed = self.result({"id": "gnome-calculator", "error": "apt-get reinstall failed"})
        for action in ("reinstall", "update", "update-all"):
            for helped in (True, False):
                with self.subTest(action=action, helped=helped):
                    text = problem.failure_dialog_text(action, "Calculator", failed, helped, offline=True)
                    self.assertEqual(self.OFFLINE, text.body)
                    self.assertEqual("gnome-calculator: apt-get reinstall failed", text.details)
        self.assertEqual("Calculator was not reinstalled",
                         problem.failure_dialog_text("reinstall", "Calculator", failed, True, offline=True).heading)

    def test_online_or_a_job_without_network_keeps_the_generic_sentence(self) -> None:
        failed = self.result({"id": "gnome-calculator", "error": "x"})
        online = problem.failure_dialog_text("reinstall", "Calculator", failed, True)
        self.assertIn("The App Center could not finish.", online.body)
        for action in ("remove", "stop", "start", "restart", "enable", "disable", "logs"):
            with self.subTest(action=action):
                text = problem.failure_dialog_text(action, "Calculator", failed, True, offline=True)
                self.assertIn("The App Center could not finish.", text.body)

    def test_a_code_the_app_center_explains_wins(self) -> None:
        failed = self.result({"id": "nginx", "code": "locked"})
        text = problem.failure_dialog_text("update", "nginx", failed, True, offline=True)
        self.assertEqual("The computer needs it as it is, so the App Center changed nothing.", text.body)

    def test_the_would_remove_sentence_names_the_update_manager(self) -> None:
        text = problem.failure_dialog_text("update", "nginx", FailureDialogTextTest.result(
            {"id": "nginx", "code": "would-remove"}), True)
        self.assertEqual("Updating it would remove other software, so the App Center left it as it is. Update it "
                         "through the Update Manager.", text.body)


class RemovalPlanTest(unittest.TestCase):
    """What removing an entry takes with it (rowmodel.entry_removal_plan, in the window's worker thread), before its
    dialog asks: the helper's own simulation and lock rule."""

    def plan(self, target: Entry, method: str = "", *, fake: bool = False, removes=("nginx", "nginx-common"),
             orphans=("libnginx-mod-x",), packages=None) -> RemovalPlan:
        from test_protected import fake_run, pkg, remv

        self.read = 0

        def read() -> dict:
            self.read += 1
            names = packages or (*removes, *orphans)
            return {name: pkg(name) for name in names}

        wanted = tuple(target.packages)
        run = fake_run({("remove", "--", *wanted): remv(*removes), ("autoremove",): remv(),
                        ("remove", "--autoremove", "--", *wanted): remv(*removes, *orphans)})
        return rowmodel.entry_removal_plan(target, method, fake=fake, rules_file=PROTECTED_FILE,
                                           running_kernel="6.14.0-37-generic", read_packages=read, run=run)

    def test_an_entry_without_packages_has_nothing_to_simulate(self) -> None:
        for target in (KRITA, APPIMAGE, MINIMOUSE, OFFICE):
            with self.subTest(entry=target.id):
                self.assertEqual(RemovalPlan((), (), (), (), ""), self.plan(target, "flatpak"))
                self.assertEqual(0, self.read)

    def test_make_run_removes_the_entrys_own_packages_only(self) -> None:
        self.assertEqual(RemovalPlan(("nginx", "nginx-common"), ("nginx", "nginx-common"), (), (), ""),
                         self.plan(NGINX, fake=True))
        self.assertEqual(0, self.read)   # the scan fixture's packages are not on this computer

    def test_the_simulation_names_what_goes_with_it(self) -> None:
        for method in ("", "apt", "preinstalled"):
            with self.subTest(method=method):
                found = self.plan(NGINX, method)
                self.assertEqual((("nginx", "nginx-common"), ("libnginx-mod-x",), ""),
                                 (found.removed, found.orphans, found.error))
                self.assertEqual(1, self.read)

    def test_the_catalogs_own_removal_leaves_the_orphans(self) -> None:
        for method in rowmodel.CATALOG_REMOVALS:
            with self.subTest(method=method):
                found = self.plan(NGINX, method)
                self.assertEqual((("nginx", "nginx-common"), (), ""), (found.removed, found.orphans, found.error))

    def test_a_lock_still_refuses_it(self) -> None:
        # The catalog's removal leaves the orphans, but a locked package it would take refuses it all the same.
        found = self.plan(NGINX, "recipe", removes=("nginx", "nginx-common", "network-manager"))
        self.assertEqual("locked", found.error)
        self.assertIn(("network-manager", "core"), found.locked)

    def test_removing_console_setup_is_refused_through_the_x_server_locks(self) -> None:
        console = replace(NGINX, packages=("console-setup",))
        found = self.plan(console, removes=("console-setup", "xserver-xorg", "xserver-xorg-core", "xorg"), orphans=())
        self.assertEqual("locked", found.error)
        self.assertIn(("xserver-xorg-core", "core"), found.locked)
        self.assertNotIn("xorg", [name for name, _reason in found.locked])

    def test_the_session_of_every_desktop_is_locked(self) -> None:
        # Ruling R62: the helper (pkexec gives it no desktop session) locks the session packages of every desktop, so
        # the plan does too: on Cinnamon, a removal that takes Xfce's panel with it is refused before the password.
        thunderbird = replace(NGINX, packages=("thunderbird",))
        with patch.dict(os.environ, {"XDG_CURRENT_DESKTOP": "X-Cinnamon"}):
            found = self.plan(thunderbird, removes=("thunderbird", "xfce4-panel"), orphans=())
        self.assertEqual("locked", found.error)
        self.assertIn(("xfce4-panel", "session"), found.locked)


@unittest.skipUnless(TYPELIBS, "needs the GTK 4 and libadwaita typelibs")
class FakePlanTests(unittest.TestCase):
    """The window's removal plan is the fake one (`make run`) only with the fake helper, as useractions decides it
    (final review F14): CARAMOS_APP_CENTER_FAKE_HELPER is "1"."""

    def fake_flag(self, environ: dict[str, str]) -> bool:
        import gi

        gi.require_version("Gtk", "4.0")
        gi.require_version("Adw", "1")
        from caramos_app_center.ui import entry_actions   # imports Adw; nothing here needs a display

        seen = []
        with patch.dict(os.environ, environ, clear=True), \
                patch.object(rowmodel, "entry_removal_plan", lambda entry, method, **kw: seen.append(kw["fake"])):
            entry_actions.EntryActions(None).removal_plan(NGINX, "")
        return seen[0]

    def test_only_the_fake_helper_gets_the_fake_plan(self) -> None:
        self.assertTrue(self.fake_flag({"CARAMOS_APP_CENTER_FAKE_HELPER": "1"}))
        self.assertTrue(self.fake_flag({"CARAMOS_APP_CENTER_FAKE_HELPER": "1",
                                        "CARAMOS_APP_CENTER_FAKE_INVENTORY": "/x/scan.json"}))
        self.assertFalse(self.fake_flag({"CARAMOS_APP_CENTER_FAKE_INVENTORY": "/x/scan.json"}))
        self.assertFalse(self.fake_flag({"CARAMOS_APP_CENTER_FAKE_HELPER": "0"}))
        self.assertFalse(self.fake_flag({}))


if __name__ == "__main__":
    unittest.main()
