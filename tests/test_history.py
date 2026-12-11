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


class CatalogApp:
    """The fields of catalog.App that change_days reads."""

    def __init__(self, app_id, name, method, targets=(), detect=None):
        self.id, self.name, self.method, self.targets, self.detect = app_id, name, method, tuple(targets), detect


CATALOG = [CatalogApp("vlc", "VLC", "apt", ["vlc"], {"deb": "vlc"}),
           CatalogApp("chinese-input", "Gõ tiếng Trung", "apt", ["fcitx5-pinyin", "fcitx5-table"],
                      {"deb": "fcitx5-pinyin"}),
           CatalogApp("ventoy", "Ventoy", "recipe", ["ventoy"], {"file": "/opt/ventoy/VentoyGUI.x86_64"}),
           CatalogApp("google-chrome", "Google Chrome", "recipe", ["google-chrome"], {"deb": "google-chrome-stable"}),
           CatalogApp("onlyoffice", "ONLYOFFICE", "flatpak", ["org.onlyoffice.desktopeditors"])]


def apt_change(when, installed=(), upgraded=(), removed=()):
    return AptEvent(when, "apt-get install", "", tuple(installed), tuple(upgraded), tuple(removed))


class ChangeDaysTests(unittest.TestCase):
    """The History page's list (ui/history.py)."""

    def days(self, apt=(), flatpak=(), records=(), entries=ENTRIES, archive=None):
        return history.change_days(entries, CATALOG, list(apt), list(flatpak), list(records), NOW, archive=archive)

    def kinds(self, days):
        return [(day.day.isoformat(), [(c.kind, c.name) for c in day.changes], day.system_count) for day in days]

    def test_installs_removals_and_updates_by_day_newest_first(self):
        apt = [apt_change(datetime(2026, 12, 3, 9, 0), installed=[("vlc", "3.0", False), ("libvlc5", "3.0", True)]),
               apt_change(datetime(2026, 12, 4, 9, 0), upgraded=[("firefox", "1", "1:133.0+linuxmint1-1"),
                                                                ("libfoo1", "1", "2"), ("libbar2", "1", "2")]),
               apt_change(datetime(2026, 12, 5, 9, 0), removed=["vlc", "libvlc5"])]
        days = self.days(apt)
        self.assertEqual([("2026-12-05", [("remove", "VLC")], 0),
                          ("2026-12-04", [("update", "Firefox")], 2),
                          ("2026-12-03", [("install", "VLC")], 0)], self.kinds(days))
        update = days[1].changes[0]
        self.assertEqual(("133.0", "catalog:firefox", ""), (update.version, update.entry_id, update.catalog_id))
        self.assertEqual(("vlc", "vlc"), (days[0].changes[0].catalog_id, days[0].changes[0].package))

    def test_nothing_older_than_ninety_days(self):
        apt = [apt_change(datetime(2026, 9, 5, 9, 0), installed=[("vlc", "3.0", False)]),
               apt_change(datetime(2026, 9, 7, 9, 0), installed=[("vlc", "3.0", False)])]
        self.assertEqual(["2026-09-07"], [day.day.isoformat() for day in self.days(apt)])

    def test_one_app_once_per_install_even_from_several_logs(self):
        # Gõ tiếng Trung: two packages in apt's log; Google Chrome: apt's line and the helper's record.
        apt = [apt_change(datetime(2026, 12, 5, 9, 0), installed=[("fcitx5-pinyin", "5", False),
                                                                 ("fcitx5-table", "5", False)]),
               apt_change(datetime(2026, 12, 5, 10, 0), installed=[("google-chrome-stable", "131", False)])]
        records = [{"time": "2026-12-05T10:01:00", "action": "install", "items": ["google-chrome"], "ok": True},
                   {"time": "2026-12-05T11:00:00", "action": "install", "items": ["ventoy"], "ok": True},
                   {"time": "2026-12-05T12:00:00", "action": "install", "items": ["ventoy"], "ok": False}]
        self.assertEqual([("2026-12-05", [("install", "Ventoy"), ("install", "Google Chrome"),
                                          ("install", "Gõ tiếng Trung")], 0)], self.kinds(self.days(apt, records=records)))

    def test_an_install_is_not_also_an_update(self):
        apt = [apt_change(datetime(2026, 12, 5, 9, 0), installed=[("openssh-server", "9", False)],
                          upgraded=[("openssh-client", "9.6", "9.6p1-3ubuntu13.5")])]
        ssh = [entry("deb:openssh", "Kết nối SSH", ["openssh-server", "openssh-client"])]
        self.assertEqual([("2026-12-05", [("install", "Kết nối SSH")], 0)], self.kinds(self.days(apt, entries=ssh)))

    def test_libraries_and_translations_are_left_out(self):
        # A library apt brought along, a language's translations of an app that was there already, a library
        # someone installed by hand: no app, so not shown.
        apt = [apt_change(datetime(2026, 12, 5, 9, 0), installed=[("libvlc5", "3", True), ("firefox-locale-vi", "1", False),
                                                                 ("libfoo1", "1", False)],
                          removed=["libold1", "hunspell-vi"])]
        self.assertEqual([], self.days(apt))

    def test_a_removed_package_shows_when_it_is_an_app_of_the_archive(self):
        asked: list[bool] = []

        def archive():
            asked.append(True)
            return {"gparted": ("GParted", "gparted")}

        # htop: installed and removed in a terminal, no app of the archive; sssd: taken away by the installer.
        apt = [apt_change(datetime(2026, 12, 4, 9, 0), installed=[("gparted", "1.5", False), ("htop", "3", False)]),
               apt_change(datetime(2026, 12, 5, 9, 0), removed=["gparted", "htop", "sssd", "libold1"])]
        days = self.days(apt, archive=archive)
        self.assertEqual([("2026-12-05", [("remove", "GParted")], 0),
                          ("2026-12-04", [("install", "GParted")], 0)], self.kinds(days))
        self.assertEqual(("gparted", "gparted"), (days[0].changes[0].package, days[0].changes[0].icon))
        self.assertEqual([True], asked)   # read once
        # Installed again since: both rows read as Installed names it.
        back = [*ENTRIES, entry("deb:gparted", "GParted", ["gparted"])]
        again = self.days([*apt, apt_change(datetime(2026, 12, 5, 10, 0), installed=[("gparted", "1.5", False)])],
                          entries=back, archive=archive)
        self.assertEqual([("install", "GParted"), ("remove", "GParted")], self.kinds(again)[0][1])
        self.assertEqual("deb:gparted", again[0].changes[1].entry_id)

    def test_flatpak_apps_and_runtimes(self):
        flatpak = [FlatpakEvent(datetime(2026, 12, 5, 9, 0), "deploy install", "org.onlyoffice.desktopeditors",
                                "stable", "system"),
                   FlatpakEvent(datetime(2026, 12, 5, 9, 0), "deploy install", "org.freedesktop.Platform", "24.08",
                                "system"),
                   FlatpakEvent(datetime(2026, 12, 5, 10, 0), "deploy update", "org.gnome.Platform", "47", "system"),
                   FlatpakEvent(datetime(2026, 12, 5, 11, 0), "uninstall", "io.github.example.Notes", "stable",
                                "user")]
        self.assertEqual([("2026-12-05", [("remove", "Notes"), ("install", "ONLYOFFICE")], 1)],
                         self.kinds(self.days(flatpak=flatpak)))

    def test_nothing_the_installer_did(self):
        apt = [apt_change(datetime(2026, 12, 4, 10, 58), removed=["gparted"]),
               apt_change(datetime(2026, 12, 4, 11, 13), installed=[("vlc", "3.0", False)])]
        days = history.change_days(ENTRIES, CATALOG, apt, [], [], NOW, since=datetime(2026, 12, 4, 11, 0, 13),
                                   archive=lambda: {"gparted": ("GParted", "gparted")})
        self.assertEqual([("2026-12-04", [("install", "VLC")], 0)], self.kinds(days))

    def test_change_day_json_round_trip(self):
        apt = [apt_change(datetime(2026, 12, 3, 9, 0), installed=[("vlc", "3.0", False)])]
        for day in self.days(apt):
            self.assertEqual(day, history.change_day_from_dict(json.loads(json.dumps(history.change_day_to_dict(day)))))


if __name__ == "__main__":
    unittest.main()
