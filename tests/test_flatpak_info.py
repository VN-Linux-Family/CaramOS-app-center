"""Flatpak readers: list, sizes, updates, history."""

from __future__ import annotations

import unittest
from datetime import datetime
from pathlib import Path

from caramos_app_center import flatpak_info as fp

FIX = Path(__file__).parent / "data" / "inventory"
NB = " "
FIG = " "


class SizeTests(unittest.TestCase):
    def test_parse_size(self):
        for text, want in (("294.5 MB", 294500000), ("1.2 GB", 1200000000), ("980.0 kB", 980000),
                           (f"1.1{NB}GB", 1100000000), ("1,1 GB", 1100000000), ("12 bytes", 12), ("1 byte", 1),
                           ("2 TB", 2 * 10**12), ("", 0), ("-", 0), ("lots", 0), ("3 XB", 0)):
            self.assertEqual(fp.parse_size(text), want, text)


class ListTests(unittest.TestCase):
    def test_parse_list_and_runtimes(self):
        apps = fp.parse_list((FIX / "cinnamon" / "flatpak-apps.txt").read_text(), "app")
        office = next(a for a in apps if a.app_id == "org.onlyoffice.desktopeditors")
        self.assertEqual((office.installation, office.origin, office.kind), ("system", "flathub", "app"))
        self.assertEqual(office.size_bytes, 1100000000)
        runtimes = fp.parse_list((FIX / "cinnamon" / "flatpak-runtimes.txt").read_text(), "runtime")
        self.assertTrue(runtimes)
        self.assertTrue(all(r.kind == "runtime" for r in runtimes))

    def test_read_flatpaks_runs_both_lists_in_c_locale(self):
        calls = []

        def run(args):
            calls.append(args)
            return "a.b\tName\t1\tstable\tsystem\tflathub\t1 kB\n" if "--app" in args else ""

        found = fp.read_flatpaks(run)
        self.assertEqual([r.kind for r in found], ["app"])
        self.assertEqual(calls[0][:6], ["env", "-u", "LC_ALL", "LC_NUMERIC=C", "LC_TIME=C", "flatpak"])
        self.assertIn("--runtime", calls[1])
        self.assertTrue(all("--no-pager" not in c for c in calls))


class UpdateTests(unittest.TestCase):
    def test_parse_updates(self):
        self.assertEqual(fp.parse_updates("org.a.B\t1.2\nfoo.Bar\t\n\n"), {"org.a.B": "1.2", "foo.Bar": ""})

    def test_read_updates(self):
        def run(args):
            if "--system" in args:
                return "org.a.B\t2.0\n"
            return ""

        self.assertEqual(fp.read_updates(run), {("system", "org.a.B"): "2.0"})


class HistoryTests(unittest.TestCase):
    NOW = datetime(2026, 12, 5, 16, 0, 0)

    def test_parse_history_fixture(self):
        events = fp.parse_history((FIX / "cinnamon" / "flatpak-history.txt").read_text(), self.NOW)
        self.assertTrue(events)
        first = events[0]
        self.assertEqual(first.time, datetime(2026, 12, 5, 15, 0, 55))
        self.assertEqual((first.change, first.installation), ("pull", "system"))
        self.assertIn("deploy install", {e.change for e in events})

    def test_year_inference(self):
        line = f"Dec{FIG}31 23:00:00\tdeploy update\ta.b\tstable\tsystem\n"
        self.assertEqual(fp.parse_history(line, datetime(2027, 1, 2))[0].time.year, 2026)
        self.assertEqual(fp.parse_history(line, datetime(2026, 12, 31, 23, 30))[0].time.year, 2026)
        early = "Dec 5 15:00:55\tpull\ta.b\tstable\tsystem\n"
        self.assertEqual(fp.parse_history(early, datetime(2026, 12, 4))[0].time.year, 2025)

    def test_bad_lines_skipped(self):
        text = "junk\nXyz 5 10:00:00\tpull\ta\tb\tsystem\nJan 2 10:00:00\tpull\n"
        self.assertEqual(fp.parse_history(text, self.NOW), [])


if __name__ == "__main__":
    unittest.main()
