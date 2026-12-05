import contextlib
import io
import json
import os
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

from caramos_app_center import aptview, inventory
from caramos_app_center.catalog import load_catalog
from inventory_fixture import APP_DATA, DATA, fixture_runner, scan_fixture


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

    def test_slow_steps_run_concurrently(self):
        # systemctl show and list-unit-files must be waiting at the same moment, or the barrier breaks and the step
        # fails.
        base = fixture_runner(DATA / "cinnamon")
        barrier = threading.Barrier(2, timeout=5)

        def run(args):
            if args[0] == "systemctl" and "--user" not in args:
                barrier.wait()
            return base(args)

        inv = scan_fixture(run=run)
        self.assertNotIn("units-system", inv.errors)

    def test_owners_do_not_wait_for_systemctl(self):
        base = fixture_runner(DATA / "cinnamon")
        asked = threading.Event()

        def run(args):
            if args[:2] == ["dpkg-query", "-S"]:
                asked.set()
            elif args[0] == "systemctl" and not asked.wait(5):
                raise OSError("owners waited for systemctl")
            return base(args)

        inv = scan_fixture(run=run)
        self.assertEqual([e for e in inv.errors if e.startswith("units")], [])

    def test_ram_inputs_are_read_in_the_pool_only_with_ram(self):
        timings = {}
        scan_fixture(with_ram=True, timings=timings)
        self.assertIn("ram-read", timings)
        self.assertIn("ram", timings)
        timings = {}
        scan_fixture(timings=timings)
        self.assertNotIn("ram-read", timings)

    def test_ram_read_failure_is_recorded_once(self):
        with mock.patch.object(inventory.memory, "read_processes", side_effect=OSError("x")):
            inv = scan_fixture(with_ram=True)
        self.assertEqual(inv.errors.count("ram"), 1)

    def test_other_architecture_view_is_keyed_by_bare_name(self):
        def reader(names):
            return {"wine32:i386": aptview.AptView("1", "1", "distro", 0, False, "Wine 32"),
                    "libc6": aptview.AptView("1", "1", "caramos-repo", 0, False, ""),
                    "libc6:i386": aptview.AptView("1", "1", "distro", 0, False, "")}

        sources, errors = inventory.collect_sources(
            catalog=load_catalog(APP_DATA / "catalog.json", recipe_dir=None), home=Path("/nonexistent"),
            environ={}, run=lambda a: "wine32\twine\t1\ti386\t1\t\toptional\tlibs\tinstalled\tx\n"
            "libc6\tglibc\t1\tamd64\t1\t\toptional\tlibs\tinstalled\tx\n"
            "libc6\tglibc\t1\ti386\t1\t\toptional\tlibs\tinstalled\tx\n" if a[:2] == ["dpkg-query", "-W"]
            else "", apt_reader=reader, root=Path("/nonexistent"))
        self.assertEqual(sources.apt_origins["wine32"], "distro")
        self.assertEqual(sources.apt_summaries["wine32"], "Wine 32")
        self.assertEqual(sources.apt_origins["libc6"], "caramos-repo")  # the native copy wins

    def test_result_does_not_depend_on_completion_order(self):
        base = fixture_runner(DATA / "cinnamon")

        def slow(delays):
            def run(args):
                time.sleep(next((d for key, d in delays.items() if key in args), 0))
                return base(args)
            return run

        first = inventory.scan_output(scan_fixture(run=slow({"flatpak": 0.2, "--user": 0.1})), None, [])
        second = inventory.scan_output(scan_fixture(run=slow({"history": 0.2, "show": 0.1, "-S": 0.05})), None, [])
        self.assertEqual(first, second)

    def test_errors_come_in_a_fixed_order(self):
        base = fixture_runner(DATA / "cinnamon")

        def run(args):
            if "flatpak" in args:
                time.sleep(0.1)
                raise OSError("no flatpak")
            if args[:2] == ["dpkg-query", "-W"]:
                raise OSError("no dpkg")
            return base(args)

        self.assertEqual(scan_fixture(run=run).errors[:2], ["dpkg", "flatpak"])

    def test_timings_name_every_step(self):
        timings = {}
        scan_fixture(timings=timings)
        for step in ("dpkg", "apt", "units-show-system", "units-files-system", "owners", "classify"):
            self.assertIn(step, timings)

    def test_apt_reader_gets_installed_package_names(self):
        seen = []

        def reader(names):
            seen.append(names)
            return {}

        scan_fixture(apt_reader=reader)
        self.assertIn("nginx", seen[0])
        self.assertEqual(seen[0], sorted(seen[0]))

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

    def test_fixture_mode_compacts_a_pretty_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "scan.json"
            path.write_text(json.dumps({"schema": 1, "name": "Tiếng Việt", "list": [1, 2]}, ensure_ascii=False,
                                       indent=1) + "\n")
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                inventory.main(["--fixture", str(path)])
        self.assertEqual(out.getvalue(), '{"schema":1,"name":"Tiếng Việt","list":[1,2]}\n')

    def test_timing_goes_to_stderr_only(self):
        err, out = io.StringIO(), io.StringIO()
        fake = scan_fixture()
        with (mock.patch.dict(os.environ, {"CARAMOS_APP_CENTER_DATA": str(APP_DATA)}),
              mock.patch.object(inventory, "scan", return_value=fake), mock.patch.object(inventory, "_lower_priority"),
              contextlib.redirect_stderr(err), contextlib.redirect_stdout(out)):
            inventory.main(["--timing"])
        self.assertIn("total", err.getvalue())
        self.assertEqual(out.getvalue().count("\n"), 1)
        json.loads(out.getvalue())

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
