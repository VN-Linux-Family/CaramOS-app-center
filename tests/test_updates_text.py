"""What the Updates page says (updates_text.py), without GTK. Tests run without a .mo file, so they assert the English
msgids."""

from __future__ import annotations

import unittest
from datetime import date, datetime

from caramos_app_center import updates, updates_text
from caramos_app_center.history import DayGroup
from caramos_app_center.model import Entry, Kind, Origin, Tab, UpdateInfo
from caramos_app_center.ui.jobs import JobResult


def entry(entry_id: str, name: str, packages=(), **fields) -> Entry:
    return Entry(id=entry_id, name=name, kind=Kind.APP, tab=Tab.YOURS, section="windows", origin=Origin.DISTRO,
                 packages=tuple(packages), **fields)


def view(apps=(), system=()) -> updates.UpdatesView:
    return updates.UpdatesView(list(apps), list(system), 310 * 1024**2, [], False, "2026-12-05T09:12:00", 1.0)


def result(failed=(), events=None) -> JobResult:
    return JobResult(not failed, False, list(failed), {}, [], events or {})


class SentenceTests(unittest.TestCase):
    def test_app_sentence(self) -> None:
        self.assertEqual("Version 26.11.20 is out; this computer has 26.10.11.",
                         updates_text.app_sentence(UpdateInfo("26.10.11", "26.11.20", 0, "zalo")))
        self.assertEqual("Version 5.3 is out.", updates_text.app_sentence(UpdateInfo("", "5.3", 0, "flatpak")))
        self.assertEqual("A fix for version 4.0.5 is out.", updates_text.app_sentence(
            UpdateInfo("4.0.5-1build5mint1+wilma", "4.0.5-1build5mint2+mint22", 0, "apt")))
        self.assertEqual("A new version is out.", updates_text.app_sentence(UpdateInfo("5.2", "", 0, "flatpak")))

    def test_system_sentence(self) -> None:
        parts = [(f"p{n}", "1", "2") for n in range(126)]
        self.assertEqual("126 parts, about 310 MB to download.", updates_text.system_sentence(view(system=parts)))
        self.assertEqual("1 part, about 310 MB to download.", updates_text.system_sentence(view(system=parts[:1])))

    def test_checked_sentence(self) -> None:
        now = datetime(2026, 12, 5, 15, 0)
        self.assertEqual("Last checked at 9:12 today.", updates_text.checked_sentence("2026-12-05T09:12:00", now))
        self.assertEqual("Last checked at 9:12 yesterday.", updates_text.checked_sentence("2026-12-04T09:12:00", now))
        self.assertEqual("", updates_text.checked_sentence("not a time", now))

    def test_history_sentence(self) -> None:
        day = date(2026, 12, 5)
        self.assertEqual("Zalo 26.11.20, LibreOffice 24.8.3 and 42 system parts.",
                         updates_text.history_sentence(DayGroup(day, ["Zalo 26.11.20", "LibreOffice 24.8.3"], 42)))
        self.assertEqual("Google Chrome 132.0.", updates_text.history_sentence(DayGroup(day, ["Google Chrome 132.0"], 0)))
        self.assertEqual("Firefox 133.0 and 1 system part.",
                         updates_text.history_sentence(DayGroup(day, ["Firefox 133.0"], 1)))
        self.assertEqual("38 system parts.", updates_text.history_sentence(DayGroup(day, [], 38)))
        self.assertEqual("", updates_text.history_sentence(DayGroup(day, [], 0)))

    def test_fixed_sentences(self) -> None:
        self.assertEqual("Needs updating through the Update Manager.", updates_text.blocked_sentence())
        self.assertEqual("The Linux kernel and graphics drivers update through the Update Manager.",
                         updates_text.kernel_sentence())
        self.assertEqual("A new version is out. It installs through the Update Center.",
                         updates_text.caramos_sentence())
        self.assertEqual("Nothing was updated in the last 30 days.", updates_text.empty_history_sentence())
        self.assertEqual("Everything on this computer is up to date.", updates_text.nothing_sentence())
        self.assertEqual("No new versions found.", updates_text.nothing_sentence(online_failed=True))
        self.assertEqual("Could not check online for new versions. Check the Internet connection, then press Check "
                         "again.", updates_text.online_failed_sentence())
        self.assertEqual("The software list is more than a day old. Refreshing it needs the administrator password.",
                         updates_text.stale_sentence())


class BlockedTests(unittest.TestCase):
    def test_a_would_remove_package_is_blocked_and_its_row_loses_the_button(self) -> None:
        events = {"firefox": {"id": "firefox", "ok": False, "code": "would-remove"},
                  "libc6": {"id": "libc6", "ok": False, "code": "locked"}}
        blocked = updates_text.blocked_packages(result(["firefox", "libc6"], events))
        self.assertEqual({"firefox"}, blocked)
        row = entry("deb:firefox", "Firefox", ["firefox", "firefox-locale-vi"])
        info = UpdateInfo("1", "2", 0, "apt", ("firefox", "firefox-locale-vi"))
        apt = {"firefox": info, "firefox-locale-vi": info}
        self.assertFalse(updates_text.row_blocked(info, row, apt, blocked))   # one package can still go
        self.assertTrue(updates_text.row_blocked(info, row, apt, {"firefox", "firefox-locale-vi"}))
        self.assertFalse(updates_text.row_blocked(UpdateInfo("1", "2", 0, "zalo"), row, apt, {"firefox"}))

    def test_failed_subject_names_the_one_app_that_failed(self) -> None:
        zalo = entry("catalog:zalo-full", "Zalo", appimage="/opt/Zalo.AppImage")
        firefox = entry("deb:firefox", "Firefox", ["firefox"])
        page = view([(zalo, UpdateInfo("1", "2", 0, "zalo")), (firefox, UpdateInfo("1", "2", 0, "apt", ("firefox",)))],
                    [("libc6", "1", "2")])
        self.assertEqual(("update", "Zalo"), updates_text.failed_subject(page, result(["zalo-full"])))
        self.assertEqual(("update", "Firefox"), updates_text.failed_subject(page, result(["firefox"])))
        self.assertEqual(("update-all", ""), updates_text.failed_subject(page, result(["firefox", "zalo-full"])))
        self.assertEqual(("update-all", ""), updates_text.failed_subject(page, result(["libc6"])))
        self.assertEqual(("update-all", ""), updates_text.failed_subject(page, result(["firefox", "libc6"])))
        self.assertEqual(("update-all", ""), updates_text.failed_subject(None, result(["firefox"])))


if __name__ == "__main__":
    unittest.main()
