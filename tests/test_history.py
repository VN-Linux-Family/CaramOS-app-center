import json
import os
import stat
import tempfile
import unittest
from datetime import date, datetime
from pathlib import Path

from caramos_app_center import history
from caramos_app_center.flatpak_info import FlatpakEvent
from caramos_app_center.model import Entry, Kind, Origin, Tab
from caramos_app_center.pkgdb import AptEvent

NOW = datetime(2026, 12, 5, 18, 0, 0)


def entry(entry_id, name, packages=(), tab=Tab.YOURS, **fields):
    return Entry(id=entry_id, name=name, kind=Kind.APP, tab=tab, section="windows", origin=Origin.DISTRO,
                 packages=tuple(packages), **fields)


def apt_event(when, upgraded=(), installed=()):
    return AptEvent(when, "apt upgrade", "", tuple(installed), tuple(upgraded), ())


ENTRIES = [entry("catalog:firefox", "Firefox", ["firefox", "firefox-locale-vi"], catalog_id="firefox"),
           entry("catalog:onlyoffice", "ONLYOFFICE", flatpak_id="org.onlyoffice.desktopeditors",
                 catalog_id="onlyoffice"),
           entry("deb:libs", "Libraries", ["libfoo1"], tab=Tab.SYSTEM)]


class DisplayVersionTests(unittest.TestCase):
    def test_display_version(self):
        for raw, shown in (("1:133.0+linuxmint1-1", "133.0"), ("1.24.0-2ubuntu7.21", "1.24.0"),
                           ("5.6.1+really5.4.5-1ubuntu0.4", "5.6.1"), ("4.0~rc1-1", "4.0"), ("26.11.20", "26.11.20"),
                           ("2:9.1.0016-1ubuntu7.9", "9.1.0016"), ("", "")):
            self.assertEqual(history.display_version(raw), shown, raw)


class RecordTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = Path(self.tmp.name) / "log" / "history.jsonl"

    def test_record_round_trip_and_mode(self):
        old = os.umask(0o077)
        self.addCleanup(os.umask, old)
        first = {"time": "2026-12-05T10:00:00+07:00", "action": "install", "items": ["zalo-full"], "ok": True}
        second = {"time": "2026-12-05T11:00:00+07:00", "action": "recipe-reinstall",
                  "items": ["Tiếng Việt\nxuống dòng"], "ok": False}
        history.append_record(first, self.path)
        history.append_record(second, self.path)
        self.assertEqual(history.read_records(self.path), [first, second])
        self.assertEqual(stat.S_IMODE(self.path.stat().st_mode), 0o644)
        self.assertEqual(stat.S_IMODE(self.path.parent.stat().st_mode), 0o755)
        self.assertEqual(len(self.path.read_text(encoding="utf-8").splitlines()), 2)

    def test_missing_file_reads_empty(self):
        self.assertEqual(history.read_records(self.path), [])

    def test_bad_lines_are_skipped(self):
        self.path.parent.mkdir()
        self.path.write_text('{"a": 1}\nnot json\n[1, 2]\n"text"\n\n{"b": 2}\n{"half": ', encoding="utf-8")
        self.assertEqual(history.read_records(self.path), [{"a": 1}, {"b": 2}])

    def test_append_after_a_crash_keeps_the_new_record(self):
        self.path.parent.mkdir()
        self.path.write_text('{"a": 1}\n{"half": ', encoding="utf-8")
        history.append_record({"c": 3}, self.path)
        self.assertEqual(history.read_records(self.path), [{"a": 1}, {"c": 3}])

    def test_symlink_at_the_file_path_is_refused(self):
        target = Path(self.tmp.name) / "target"
        target.write_text("")
        self.path.parent.mkdir()
        self.path.symlink_to(target)
        with self.assertRaises(OSError):
            history.append_record({"a": 1}, self.path)
        self.assertEqual(target.read_text(), "")


class RecentUpdatesTests(unittest.TestCase):
    def test_recent_updates_by_day(self):
        libs = tuple((f"lib{n}", "1", "2") for n in range(42))
        events = [apt_event(datetime(2026, 12, 5, 9, 30), [("firefox", "132.0", "1:133.0+linuxmint1-1"), *libs]),
                  apt_event(datetime(2026, 12, 4, 8, 0), [("firefox", "131.0", "132.0")]),
                  apt_event(datetime(2026, 12, 5, 7, 0), installed=[("newapp", "1", False)]),
                  apt_event(datetime(2026, 10, 1, 8, 0), [("firefox", "1", "2")])]
        groups = history.recent_updates(ENTRIES, events, [], [], NOW)
        self.assertEqual([g.day for g in groups], [date(2026, 12, 5), date(2026, 12, 4)])
        self.assertEqual(groups[0].items, ["Firefox 133.0"])
        self.assertEqual(groups[0].system_count, 42)
        self.assertEqual(groups[1].items, ["Firefox 132.0"])
        self.assertEqual(groups[1].system_count, 0)

    def test_nothing_older_than_the_window(self):
        old = apt_event(datetime(2026, 11, 4, 19, 0), [("firefox", "1", "2")])
        self.assertEqual(history.recent_updates(ENTRIES, [old], [], [], NOW), [])
        self.assertEqual(len(history.recent_updates(ENTRIES, [old], [], [], NOW, days=31)), 1)

    def test_system_tab_packages_count_as_system(self):
        event = apt_event(datetime(2026, 12, 5, 9, 0), [("libfoo1", "1", "2"), ("unknownpkg", "1", "2")])
        (group,) = history.recent_updates(ENTRIES, [event], [], [], NOW)
        self.assertEqual((group.items, group.system_count), ([], 2))

    def test_one_entry_updated_twice_a_day_shows_once_with_the_newest_version(self):
        events = [apt_event(datetime(2026, 12, 5, 9, 0), [("firefox", "1", "2.0-1")]),
                  apt_event(datetime(2026, 12, 5, 15, 0), [("firefox", "2.0-1", "3.0-1")])]
        (group,) = history.recent_updates(ENTRIES, events, [], [], NOW)
        self.assertEqual(group.items, ["Firefox 3.0"])

    def test_flatpak_and_helper_records(self):
        flatpak = [FlatpakEvent(datetime(2026, 12, 5, 10, 0), "deploy update", "org.onlyoffice.desktopeditors",
                                "stable", "system"),
                   FlatpakEvent(datetime(2026, 12, 5, 10, 1), "pull", "org.onlyoffice.desktopeditors", "stable", "system"),
                   FlatpakEvent(datetime(2026, 12, 5, 10, 2), "deploy update", "org.freedesktop.Platform", "25.08",
                                "system"),
                   FlatpakEvent(datetime(2026, 12, 5, 10, 3), "deploy install", "org.new.App", "stable", "system")]
        records = [{"time": "2026-12-04T09:00:00", "action": "recipe-reinstall", "items": ["firefox"], "ok": True},
                   {"time": "2026-12-04T09:05:00", "action": "install", "items": ["onlyoffice"], "ok": True},
                   {"time": "2026-12-04T09:06:00", "action": "recipe-reinstall", "items": ["onlyoffice"], "ok": False},
                   {"time": "2026-12-03T09:06:00", "action": "recipe-reinstall", "items": ["catalog:onlyoffice"],
                    "ok": True},
                   # apt and Flatpak log these updates themselves: counted once, from their logs.
                   {"time": "2026-12-02T09:00:00", "action": "pkg-upgrade", "items": ["firefox"], "ok": True},
                   {"time": "2026-12-02T09:01:00", "action": "flathub-update",
                    "items": ["org.onlyoffice.desktopeditors"], "ok": True},
                   {"time": "2026-12-02T09:02:00", "action": "pkg-reinstall", "items": ["firefox"], "ok": True},
                   {"nonsense": True}]
        groups = history.recent_updates(ENTRIES, [], flatpak, records, NOW)
        self.assertEqual([(g.day, g.items, g.system_count) for g in groups],
                         [(date(2026, 12, 5), ["ONLYOFFICE"], 1), (date(2026, 12, 4), ["Firefox"], 0),
                          (date(2026, 12, 3), ["ONLYOFFICE"], 0)])

    def test_aware_times_do_not_break_comparison(self):
        records = [{"time": "2026-12-05T09:00:00+07:00", "action": "recipe-reinstall", "items": ["firefox"],
                    "ok": True}]
        aware_now = datetime.fromisoformat("2026-12-05T12:00:00+07:00")
        (group,) = history.recent_updates(ENTRIES, [], [], records, aware_now)
        self.assertEqual(group.items, ["Firefox"])

    def test_last_update_of(self):
        firefox, office = ENTRIES[0], ENTRIES[1]
        events = [apt_event(datetime(2026, 12, 4, 8, 0), [("firefox-locale-vi", "1", "2")]),
                  apt_event(datetime(2026, 12, 5, 9, 0), [("firefox", "1", "2")]),
                  apt_event(datetime(2026, 12, 6, 9, 0), installed=[("firefox", "3", False)])]
        flatpak = [FlatpakEvent(datetime(2026, 12, 2, 10, 0), "deploy update", "org.onlyoffice.desktopeditors",
                                "stable", "system")]
        records = [{"time": "2026-12-03T09:00:00", "action": "recipe-reinstall", "items": ["onlyoffice"], "ok": True}]
        self.assertEqual(history.last_update_of(firefox, events, flatpak, records), datetime(2026, 12, 5, 9, 0))
        self.assertEqual(history.last_update_of(office, events, flatpak, records), datetime(2026, 12, 3, 9, 0))
        self.assertIsNone(history.last_update_of(ENTRIES[2], [], [], []))

    def test_only_recipe_reinstalls_count_as_updates(self):
        self.assertEqual(frozenset({"recipe-reinstall"}), history.UPDATE_ACTIONS)

    def test_day_group_json_round_trip(self):
        group = history.DayGroup(date(2026, 12, 5), ["Firefox 133.0"], 42)
        self.assertEqual(history.group_from_dict(json.loads(json.dumps(history.group_to_dict(group)))), group)


if __name__ == "__main__":
    unittest.main()
