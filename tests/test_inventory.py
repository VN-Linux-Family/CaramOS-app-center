import contextlib
import io
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from caramos_app_center import aptview, inventory
from inventory_fixture import DATA, fixture_runner, scan_fixture


class ScanTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.inv = scan_fixture()

    def test_scan_on_fixture_runner(self):
        ids = {e.id for e in self.inv.entries}
        self.assertIn("catalog:zalo-full", ids)
        self.assertIn("deb:nginx", ids)
        self.assertTrue(self.inv.baseline_known)
        self.assertNotIn("dpkg", self.inv.errors)
        self.assertTrue(self.inv.units and self.inv.autostart)

    def test_paths_are_real_not_temporary(self):
        text = inventory.scan_output(self.inv, None, [])
        self.assertNotIn(tempfile.gettempdir() + "/tmp", text)
        self.assertNotIn(tempfile.gettempdir(), text)

    def test_source_error_recorded_not_fatal(self):
        base = fixture_runner(DATA / "cinnamon")

        def run(args):
            if "flatpak" in args:
                raise OSError("no flatpak")
            return base(args)

        inv = scan_fixture(run=run)
        self.assertIn("flatpak", inv.errors)
        self.assertIn("deb:nginx", {e.id for e in inv.entries})

    def test_empty_dpkg_is_an_error_but_empty_flatpak_is_not(self):
        base = fixture_runner(DATA / "cinnamon")
        inv = scan_fixture(run=lambda a: "" if a[:2] == ["dpkg-query", "-W"] else base(a))
        self.assertIn("dpkg", inv.errors)
        inv = scan_fixture(run=lambda a: "" if "flatpak" in a else base(a))
        self.assertNotIn("flatpak", inv.errors)

    def test_output_round_trip(self):
        text = inventory.scan_output(self.inv, None, [])
        self.assertEqual(text.count("\n"), 0)
        again, updates, history = inventory.parse_scan_output(text)
        self.assertEqual(again.entries, self.inv.entries)
        self.assertEqual(again.units, self.inv.units)
        self.assertEqual(again.autostart, self.inv.autostart)
        self.assertEqual((again.baseline_known, again.scanned_at, again.errors),
                         (self.inv.baseline_known, self.inv.scanned_at, self.inv.errors))
        self.assertEqual((updates, history), (None, []))

    def test_parse_rejects_other_schema(self):
        with self.assertRaises(ValueError):
            inventory.parse_scan_output(json.dumps({"schema": 99}))
        with self.assertRaises(ValueError):
            inventory.parse_scan_output("not json")

    def test_ram_failure_is_recorded(self):
        with mock.patch.object(inventory.memory, "read_processes", side_effect=OSError("x")):
            inv = scan_fixture(with_ram=True)
        self.assertIn("ram", inv.errors)


class CommandTests(unittest.TestCase):
    def test_command_uses_nice_and_module(self):
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop(inventory.FAKE_ENV, None)
            command = inventory.inventory_command(ram=True, updates="none")
        self.assertEqual(command[:3], ["nice", "-n", "10"])
        self.assertEqual(command[3:6], [sys.executable, "-m", "caramos_app_center.inventory"])
        self.assertIn("--ram", command)
        self.assertNotIn("--fixture", command)

    def test_fixture_env_adds_fixture_flag(self):
        with mock.patch.dict(os.environ, {inventory.FAKE_ENV: "/x/scan.json"}):
            command = inventory.inventory_command(ram=False, updates="local")
        self.assertEqual(command[-2:], ["--fixture", "/x/scan.json"])
        self.assertIn("local", command)

    def test_fixture_mode_prints_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "scan.json"
            path.write_text('{"schema":1}\n')
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                self.assertEqual(inventory.main(["--fixture", str(path)]), 0)
        self.assertEqual(out.getvalue(), '{"schema":1}\n')

    def test_apt_sizes_mode(self):
        seen = []

        def reader(names):
            seen.append(list(names))
            return {"git": aptview.AptView("", "1", "distro", 1234, False, "")}

        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.assertEqual(inventory.main(["--apt-sizes", "git"], apt_reader=reader), 0)
        self.assertEqual(json.loads(out.getvalue()), {"git": 1234})
        self.assertEqual(seen, [["git"]])

    def test_shipped_fixture_parses(self):
        text = (DATA / "cinnamon" / "scan.json").read_text()
        inv, _, _ = inventory.parse_scan_output(text)
        self.assertIn("deb:nginx", {e.id for e in inv.entries})


if __name__ == "__main__":
    unittest.main()
