import contextlib
import io
import json
import os
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
from dataclasses import replace
from datetime import date, datetime, timedelta
from pathlib import Path
from unittest import mock

from caramos_app_center import aptview, flatpak_info, history, inventory, memory, scan_cache, updates
from caramos_app_center.protected import load_protected
from caramos_app_center.catalog import load_catalog
from inventory_fixture import (APP_DATA, DATA, FAKE_OFFERS, SCANNED_AT, build_root, fixture_apt_reader, fixture_runner,
                               scan_fixture)


class ScanTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.inv = scan_fixture()

    def test_the_scan_locks_the_session_packages_of_every_desktop(self):
        # Ruling R62: the scan marks what the helper locks (pkexec gives it no desktop session, so the session
        # packages of every desktop): on Xfce, Cinnamon's Files (nemo) is needed by the system as well.
        found = {e.id: e for e in scan_fixture(DATA / "xfce", desktop="XFCE").entries}
        self.assertEqual("session", found["deb:nemo"].lock)
        self.assertEqual("session", found["deb:xfce4-panel"].lock)

    def test_scan_on_fixture_runner(self):
        ids = {e.id for e in self.inv.entries}
        self.assertIn("catalog:zalo-full", ids)
        self.assertIn("deb:nginx", ids)
        self.assertTrue(self.inv.baseline_known)
        self.assertNotIn("dpkg", self.inv.errors)
        self.assertTrue(self.inv.units and self.inv.autostart)

    def test_names_people_know(self):
        # Ruling R67(b): classify.json names beat Mint's launcher names ("Những ứng dụng trình duyệt Web", and
        # "Thư viện", the word of the System tab's libraries) and bare package names.
        names = {e.id: e.name for e in self.inv.entries}
        expected = {"deb:webapp-manager": "Ứng dụng web", "deb:thingy": "Thư viện tài liệu",
                    "deb:nginx": "Máy chủ web nginx", "deb:git": "Quản lý mã nguồn Git"}
        self.assertEqual(expected, {key: names.get(key) for key in expected})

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


class InstalledAtTests(unittest.TestCase):
    def test_the_baseline_file_tells_when_the_system_was_installed(self):
        # History leaves out what the installer did before (history.change_days since=).
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self.assertIsNone(inventory._installed_at(root))
            baseline = root / "var/log/installer/initial-status.gz"
            baseline.parent.mkdir(parents=True)
            baseline.write_bytes(b"")
            moment = datetime(2026, 12, 4, 11, 0, 13)
            os.utime(baseline, (moment.timestamp(), moment.timestamp()))
            self.assertEqual(moment, inventory._installed_at(root))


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


class UpdatesStepTests(unittest.TestCase):
    NOW = datetime.fromisoformat(SCANNED_AT)

    @classmethod
    def setUpClass(cls):
        cls.inv = scan_fixture(offers=FAKE_OFFERS)
        cls.protected = load_protected(APP_DATA / "protected.json")
        cls.releases = json.loads((DATA.parent / "api" / "zalo-releases.json").read_text(encoding="utf-8"))

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.cache = Path(self.tmp.name) / updates.UPDATES_CACHE

    def step(self, mode, *, now=None, inv=None, **kwargs):
        return inventory.updates_and_history(inv or self.inv, self.protected, mode=mode, now=now or self.NOW,
                                             cache_file=self.cache, **kwargs)

    def test_none_gives_nothing(self):
        inv, view, recent = self.step("none")
        self.assertEqual((view, recent), (None, []))

    def test_local_reads_apt_and_the_cache_and_never_the_network(self):
        def boom(*args):
            raise AssertionError("local must not run commands or fetch")

        inv, view, recent = self.step("local", strict_run=boom, fetch_zalo=boom)
        self.assertEqual({e.id for e, _ in view.apps}, {"catalog:firefox", "deb:nginx"})
        self.assertEqual([name for name, _, _ in view.system], ["libc6", "libcurl4t64"])
        self.assertEqual((view.checked_at, view.online_failed), ("", False))   # never reached the network
        self.assertTrue(recent)  # the fixture's history.log has upgrades
        self.assertFalse(self.cache.exists())
        self.assertEqual(inv.errors, self.inv.errors)

    def test_local_uses_answers_kept_by_a_network_check(self):
        flatpak = {"system": "org.onlyoffice.desktopeditors\t10.1.0\n", "user": ""}
        calls = []

        def strict(args):
            calls.append(args)
            return flatpak["system" if "--system" in args else "user"]

        later = self.NOW + timedelta(days=1)   # after the fixture's own Flatpak history
        _, view, _ = self.step("network", now=later, strict_run=strict, fetch_zalo=lambda: self.releases)
        rows = {e.id: i for e, i in view.apps}
        self.assertEqual(rows["catalog:onlyoffice"].source, "flatpak")
        self.assertEqual(rows["catalog:zalo-full"].new, "26.11.20")
        self.assertTrue(calls)
        _, again, _ = self.step("local")
        self.assertEqual(again, view)

    def test_network_failures_are_listed_and_the_scan_goes_on(self):
        def down(args):
            raise OSError("offline")

        def limited():
            raise urllib.error.HTTPError("https://api.github.com", 403, "rate limit", {}, None)

        inv, view, _ = self.step("network", strict_run=down, fetch_zalo=limited)
        self.assertEqual(inv.errors[-2:], ["flatpak-updates", "zalo"])
        self.assertEqual({e.id for e, _ in view.apps}, {"catalog:firefox", "deb:nginx"})

    # The last check that reached the network (R5, R6)

    @staticmethod
    def moment(text: str) -> datetime:
        """checked_at is shown in the machine's zone: compare the instant, not the string."""
        return datetime.fromisoformat(text)

    def test_a_network_check_that_worked_keeps_its_time_and_local_shows_it(self):
        quiet = lambda args: ""  # noqa: E731
        later = self.NOW + timedelta(hours=3)
        _, view, _ = self.step("network", now=later, strict_run=quiet, fetch_zalo=lambda: self.releases)
        self.assertEqual((self.moment(view.checked_at), view.online_failed), (later, False))
        self.assertEqual(updates.online_checked(self.cache), later.timestamp())
        _, again, _ = self.step("local", now=later + timedelta(hours=1))
        self.assertEqual((self.moment(again.checked_at), again.online_failed), (later, False))

    def test_a_scan_with_no_network_step_to_run_still_counts_as_a_check(self):
        bare = replace(self.inv, entries=[e for e in self.inv.entries if not e.flatpak_id and e.appimage == ""],
                       sources=replace(self.inv.sources, zalo_state=None))
        _, view, _ = self.step("network", inv=bare, strict_run=lambda args: 1 / 0, fetch_zalo=lambda: 1 / 0)
        self.assertEqual((self.moment(view.checked_at), view.online_failed), (self.NOW, False))

    def test_a_failed_online_check_keeps_the_older_time_and_says_so(self):
        down = self.fail_flatpak
        _, view, _ = self.step("network", strict_run=down, fetch_zalo=lambda: self.releases)
        self.assertEqual((view.checked_at, view.online_failed), ("", True))   # never reached the network
        self.assertIsNone(updates.online_checked(self.cache))
        quiet = lambda args: ""  # noqa: E731
        first = self.NOW - timedelta(days=1)
        self.step("network", now=first, strict_run=quiet, fetch_zalo=lambda: self.releases)
        _, view, _ = self.step("network", strict_run=down, fetch_zalo=lambda: self.releases)
        self.assertEqual((self.moment(view.checked_at), view.online_failed), (first, True))
        _, local, _ = self.step("local")
        self.assertEqual((self.moment(local.checked_at), local.online_failed), (first, False))

    def test_a_failed_zalo_step_alone_is_a_failed_online_check(self):
        def limited():
            raise urllib.error.HTTPError("https://api.github.com", 403, "rate limit", {}, None)

        _, view, _ = self.step("network", strict_run=lambda args: "", fetch_zalo=limited)
        self.assertTrue(view.online_failed)
        self.assertEqual(view.checked_at, "")

    @staticmethod
    def fail_flatpak(args):
        raise OSError("offline")

    # A Flatpak updated outside the App Center (R2)

    def cached_row(self):
        return {("system", "org.onlyoffice.desktopeditors"): "10.1.0"}

    def local_rows(self, *events):
        checked = self.NOW.timestamp()
        updates.save_flatpak(self.cache, self.cached_row(), checked)
        inv = replace(self.inv, sources=replace(self.inv.sources, flatpak_events=list(events)))
        _, view, _ = self.step("local", inv=inv)
        return {e.id for e, _ in view.apps}

    def event(self, change, *, app="org.onlyoffice.desktopeditors", installation="system", after=True):
        moment = datetime.fromtimestamp(self.NOW.timestamp()) + timedelta(minutes=5 if after else -5)
        return flatpak_info.FlatpakEvent(moment, change, app, "stable", installation)

    def test_a_cached_row_goes_when_history_shows_a_later_update_or_install(self):
        self.assertIn("catalog:onlyoffice", self.local_rows())
        for change in ("deploy update", "deploy install"):
            with self.subTest(change=change):
                self.assertNotIn("catalog:onlyoffice", self.local_rows(self.event(change)))

    def test_a_cached_row_stays_for_an_older_event_another_app_installation_or_uninstall(self):
        for name, found in (("before the check", self.event("deploy update", after=False)),
                            ("another app", self.event("deploy update", app="org.gimp.GIMP")),
                            ("another installation", self.event("deploy update", installation="user")),
                            ("an uninstall", self.event("deploy uninstall")),
                            ("a pull", self.event("pull"))):
            with self.subTest(name):
                self.assertIn("catalog:onlyoffice", self.local_rows(found))

    def test_a_network_check_does_not_prune_what_it_reads(self):
        inv = replace(self.inv, sources=replace(self.inv.sources, flatpak_events=[self.event("deploy update")]))
        flatpak = "org.onlyoffice.desktopeditors\t10.1.0\n"
        _, view, _ = self.step("network", inv=inv, strict_run=lambda args: flatpak if "--system" in args else "",
                               fetch_zalo=lambda: self.releases)
        self.assertIn("catalog:onlyoffice", {e.id for e, _ in view.apps})

    def test_network_mode_prunes_the_cached_flatpak_list_when_the_check_fails(self):
        updates.save_flatpak(self.cache, self.cached_row(), self.NOW.timestamp())
        inv = replace(self.inv, sources=replace(self.inv.sources, flatpak_events=[self.event("deploy update")]))

        def down(args):
            raise OSError("offline")

        inv, view, _ = self.step("network", inv=inv, strict_run=down, fetch_zalo=lambda: self.releases)
        self.assertIn("flatpak-updates", inv.errors)
        self.assertNotIn("catalog:onlyoffice", {e.id for e, _ in view.apps})

    def test_zalo_is_asked_once_per_interval(self):
        seen = []
        quiet = lambda args: ""  # noqa: E731
        self.step("network", strict_run=quiet, fetch_zalo=lambda: seen.append(1) or self.releases)
        self.step("network", strict_run=quiet, fetch_zalo=lambda: seen.append(1) or self.releases)
        self.assertEqual(seen, [1])

    def test_scan_output_round_trip_with_updates_and_history(self):
        inv, view, recent = self.step("local")
        text = inventory.scan_output(inv, view, recent)
        self.assertEqual(text.count("\n"), 0)
        parsed, parsed_view, parsed_recent = inventory.parse_scan_output(text)
        self.assertEqual(parsed_view, view)
        self.assertEqual(parsed_recent, recent)
        self.assertEqual(parsed.entries, inv.entries)
        self.assertIsInstance(parsed_recent[0].day, date)

    def test_scan_output_without_updates_round_trips(self):
        _, view, recent = inventory.parse_scan_output(inventory.scan_output(self.inv, None, []))
        self.assertEqual((view, recent), (None, []))

    def test_app_center_records_are_read_from_the_rooted_log(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            record = {"time": "2026-12-05T10:00:00+07:00", "action": "install", "items": ["zalo-full"], "ok": True}
            history.append_record(record, root / "var/log/caramos-app-center/history.jsonl")
            catalog = load_catalog(APP_DATA / "catalog.json", recipe_dir=None)
            sources, _ = inventory.collect_sources(catalog=catalog, home=root / "home", environ={}, run=lambda a: "",
                                                   root=root)
        self.assertEqual(sources.app_center_records, [record])

    def test_file_sizes_and_times_include_the_appimage_of_a_catalog_app(self):
        path = "/opt/chitup-office/CHITUP-Office.AppImage"
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / path.lstrip("/")).parent.mkdir(parents=True)
            (root / path.lstrip("/")).write_bytes(b"x" * 1234)
            os.utime(root / path.lstrip("/"), (1_765_000_000, 1_765_000_000))
            catalog = load_catalog(APP_DATA / "catalog.json", recipe_dir=None)
            sources, _ = inventory.collect_sources(catalog=catalog, home=root / "home", environ={}, run=lambda a: "",
                                                   root=root)
        self.assertEqual(1234, sources.file_sizes[path])
        self.assertEqual(1_765_000_000, sources.file_mtimes[path])

    def test_main_updates_local_prints_updates_and_times_the_step(self):
        err, out = io.StringIO(), io.StringIO()
        env = {"CARAMOS_APP_CENTER_DATA": str(APP_DATA), "XDG_CACHE_HOME": self.tmp.name}
        with (mock.patch.dict(os.environ, env), mock.patch.object(inventory, "scan", return_value=self.inv),
              mock.patch.object(inventory, "_lower_priority"), contextlib.redirect_stderr(err),
              contextlib.redirect_stdout(out)):
            self.assertEqual(inventory.main(["--updates", "local", "--timing"]), 0)
        self.assertIn("updates", err.getvalue())
        _, view, recent = inventory.parse_scan_output(out.getvalue())
        self.assertEqual(len(view.apps), 2)
        self.assertTrue(recent)

    def test_cache_dir_is_under_xdg_cache(self):
        with mock.patch.dict(os.environ, {"XDG_CACHE_HOME": "/x"}):
            self.assertEqual(updates.cache_dir(Path("/h"), os.environ) / updates.UPDATES_CACHE,
                             Path("/x/caramos-app-center/updates.json"))


SENTINEL = "/usr/bin/dpkg-query"
ENVIRON = {"XDG_CURRENT_DESKTOP": "X-Cinnamon", "LANG": "vi_VN.UTF-8"}  # what scan_fixture scans with


class ScanCacheTests(unittest.TestCase):
    """The scan child keeps owners and apt views between scans, keyed on their inputs."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name) / "root"
        self.root.mkdir()
        build_root(DATA / "cinnamon", self.root)
        self.cache = Path(self.tmp.name) / "cache"
        self.base = fixture_runner(DATA / "cinnamon")
        self.asked: list[list[str]] = []
        self.reads: list[list[str]] = []
        self.reader = fixture_apt_reader(DATA / "cinnamon")

    def run_dpkg(self, args):
        if args[:2] == ["dpkg-query", "-S"]:
            self.asked.append(args[3:])
        return self.base(args)

    def read_apt(self, names):
        self.reads.append(list(names))
        return self.reader(names)

    def scan(self, *, cache=True, **kwargs):
        kwargs.setdefault("run", self.run_dpkg)
        kwargs.setdefault("apt_reader", self.read_apt)
        return scan_fixture(root=self.root, cache_dir=self.cache if cache else None, **kwargs)

    def asked_paths(self, sentinel: bool = False):
        """Every path dpkg-query -S was asked about; the sentinel the cached scan adds to each query is left out."""

        return {path for chunk in self.asked for path in chunk if sentinel or path != SENTINEL}

    def test_second_scan_asks_dpkg_for_nothing(self):
        first = self.scan()
        everything = self.asked_paths()
        self.assertTrue(everything)
        self.asked.clear()
        second = self.scan()
        self.assertEqual(self.asked, [])
        self.assertEqual(second.sources.owners, first.sources.owners)

    def test_first_scan_asks_every_path_as_without_the_cache(self):
        self.scan(cache=False)
        plain = self.asked_paths()
        self.asked.clear()
        self.scan()
        self.assertEqual(self.asked_paths(), plain)
        self.assertFalse([p for p in plain if p.startswith("/home/")])  # home is left out in both modes

    def test_owners_equal_with_and_without_the_cache(self):
        plain = self.scan(cache=False)
        self.scan()
        cached = self.scan()
        self.assertEqual(cached.sources.owners, plain.sources.owners)
        self.assertEqual(inventory.scan_output(cached, None, []), inventory.scan_output(plain, None, []))

    def test_a_new_launcher_asks_only_for_its_spellings(self):
        self.scan()
        self.asked.clear()
        launcher = self.root / "usr/share/applications/zzz-new.desktop"
        launcher.write_text("[Desktop Entry]\nType=Application\nName=Zzz\nExec=/usr/bin/zzz\n")
        inv = self.scan()
        self.assertEqual(self.asked_paths(), {"/usr/share/applications/zzz-new.desktop"})
        self.assertNotIn("/usr/share/applications/zzz-new.desktop", inv.sources.owners)

    def test_changed_status_asks_for_every_path_again(self):
        self.scan()
        everything = self.asked_paths()
        self.asked.clear()
        (self.root / "var/lib/dpkg/status").write_text("changed")
        self.scan()
        self.assertEqual(self.asked_paths(), everything)

    def test_unowned_answers_are_remembered(self):
        # Something is owned, so dpkg answered; the unowned ones must not be asked again.
        self.scan()
        data = scan_cache.load(self.cache / "owners.json", scan_cache.dpkg_key(self.root))
        self.assertIn("", data.values())
        self.assertIn("systemd", data.values())

    def test_a_silent_dpkg_is_not_remembered_as_no_owner(self):
        self.scan(run=lambda args: "" if args[:2] == ["dpkg-query", "-S"] else self.base(args))
        self.assertEqual(scan_cache.load(self.cache / "owners.json", scan_cache.dpkg_key(self.root)), {})

    def test_a_lone_new_unowned_path_is_stored_after_one_scan(self):
        self.scan()
        self.asked.clear()
        launcher = self.root / "usr/share/applications/zzz-lone.desktop"
        launcher.write_text("[Desktop Entry]\nType=Application\nName=Zzz\nExec=/opt/zzz/zzz\n")
        self.scan()
        self.assertIn("/usr/share/applications/zzz-lone.desktop", self.asked_paths())
        self.assertTrue(all("zzz-lone.desktop" in path for path in self.asked_paths()))
        self.assertTrue(all(SENTINEL in chunk for chunk in self.asked))
        stored = scan_cache.load(self.cache / "owners.json", scan_cache.dpkg_key(self.root))
        self.assertEqual(stored["/usr/share/applications/zzz-lone.desktop"], "")
        self.asked.clear()
        self.scan()
        self.assertEqual(self.asked, [])

    def test_the_sentinel_is_never_stored_nor_returned_unless_asked(self):
        inv = self.scan()
        stored = scan_cache.load(self.cache / "owners.json", scan_cache.dpkg_key(self.root))
        self.assertNotIn(SENTINEL, stored)
        self.assertNotIn(SENTINEL, inv.sources.owners)
        self.assertTrue(all(chunk.count(SENTINEL) == 1 for chunk in self.asked))

    def test_a_sentinel_asked_for_its_own_sake_is_stored(self):
        owners, learned = {}, {}
        run = lambda args: "dpkg: /usr/bin/dpkg-query\n"
        found = inventory._owners_of({SENTINEL}, run, owners, learned)
        self.assertEqual(found, {SENTINEL: "dpkg"})
        self.assertEqual(learned[SENTINEL], "dpkg")

    def test_the_uncached_scan_adds_no_sentinel(self):
        self.scan(cache=False)
        self.assertTrue(self.asked)
        self.assertEqual(self.asked_paths(sentinel=True), self.asked_paths())

    def test_per_run_and_removable_paths_are_never_asked_nor_stored(self):
        procs = [memory.Proc(1, 0, 1000, "/tmp/.mount_zaloXY/AppRun", "", "", None),
                 memory.Proc(2, 0, 1000, "/media/user/disk/prog", "", "", None),
                 memory.Proc(3, 0, 1000, "/usr/bin/zzzprog", "", "", None)]
        run = lambda args: ("zzz: /usr/bin/zzzprog\ndpkg: /usr/bin/dpkg-query\n" if args[:2] == ["dpkg-query", "-S"]
                            else self.base(args))

        def counted(args):
            if args[:2] == ["dpkg-query", "-S"]:
                self.asked.append(args[3:])
            return run(args)

        with mock.patch.object(inventory.memory, "read_processes", return_value=procs):
            self.scan(with_ram=True, run=counted)
            asked = self.asked_paths()
            self.assertIn("/usr/bin/zzzprog", asked)
            self.assertFalse([p for p in asked if p.startswith(("/tmp/", "/media/"))])
            stored = scan_cache.load(self.cache / "owners.json", scan_cache.dpkg_key(self.root))
            self.assertFalse([p for p in stored if p.startswith(("/tmp/", "/media/"))])
            self.asked.clear()
            self.scan(with_ram=True, run=counted)
        self.assertEqual(self.asked, [])

    def test_every_unownable_folder_is_left_out_in_both_modes(self):
        paths = {f"{folder}/x" for folder in inventory.UNOWNABLE_DIRS} | {"/usr/bin/real"}
        for known, learned in (({}, {}), (None, None)):
            seen = []
            inventory._owners_of(paths, lambda args: seen.append(args[3:]) or "dpkg: /usr/bin/dpkg-query\n", known,
                                 learned)
            self.assertEqual({p for chunk in seen for p in chunk} - {SENTINEL}, {"/usr/bin/real", "/bin/real"})

    def test_the_kept_owners_start_again_past_the_cap(self):
        self.scan()
        self.asked.clear()
        before = scan_cache.load(self.cache / "owners.json", scan_cache.dpkg_key(self.root))
        launcher = self.root / "usr/share/applications/zzz-cap.desktop"
        launcher.write_text("[Desktop Entry]\nType=Application\nName=Zzz\nExec=/usr/bin/zzz\n")
        with mock.patch.object(inventory, "MAX_KEPT_OWNERS", len(before)):
            self.scan()
        after = scan_cache.load(self.cache / "owners.json", scan_cache.dpkg_key(self.root))
        self.assertTrue(after)
        self.assertLess(len(after), len(before))
        self.assertTrue(all("zzz-cap.desktop" in path for path in after))

    def test_home_paths_are_never_asked_nor_stored(self):
        home = self.root / "home"
        (home / ".local/share/applications").mkdir(parents=True, exist_ok=True)
        (home / ".local/share/applications/mine.desktop").write_text(
            "[Desktop Entry]\nType=Application\nName=Mine\nExec=/home/u/Mine.AppImage\n")
        proc = memory.Proc(1, 0, 1000, "/home/me/Mine.AppImage", "", "", None)
        with mock.patch.object(inventory.memory, "read_processes", return_value=[proc]):
            self.scan(with_ram=True)
        self.assertTrue(self.asked_paths())
        self.assertFalse([p for p in self.asked_paths() if p.startswith("/home/")])
        stored = scan_cache.load(self.cache / "owners.json", scan_cache.dpkg_key(self.root))
        self.assertFalse([p for p in stored if p.startswith("/home/")])

    def test_running_programs_share_the_cache(self):
        procs = [memory.Proc(1, 0, 0, "/usr/bin/zzzprog", "", "", None)]
        run = lambda args: "zzz: /usr/bin/zzzprog\ndpkg: /usr/bin/dpkg-query\n" if args[:2] == ["dpkg-query", "-S"] else self.run_dpkg(args)
        with mock.patch.object(inventory.memory, "read_processes", return_value=procs):
            self.scan(with_ram=True, run=lambda a: self.asked.append(a[3:]) or run(a) if a[:2] == ["dpkg-query", "-S"]
                      else run(a))
            self.assertIn("/usr/bin/zzzprog", self.asked_paths())
            self.asked.clear()
            self.scan(with_ram=True)
        self.assertEqual(self.asked, [])

    def test_ram_owners_without_cache_are_as_before(self):
        procs = [memory.Proc(1, 0, 0, "/usr/bin/gedit", "", "", None)]
        run = lambda args: ("gedit: /usr/bin/gedit\ndpkg: /usr/bin/dpkg-query\n" if args[:2] == ["dpkg-query", "-S"]
                            else self.base(args))
        with mock.patch.object(inventory.memory, "read_processes", return_value=procs):
            plain = inventory._collect(catalog=load_catalog(APP_DATA / "catalog.json", recipe_dir=None),
                                       home=self.root / "home", environ={}, run=run, apt_reader=self.reader,
                                       root=self.root, timings=None, with_ram=True, cache_dir=None)
            cached = inventory._collect(catalog=load_catalog(APP_DATA / "catalog.json", recipe_dir=None),
                                        home=self.root / "home", environ={}, run=run, apt_reader=self.reader,
                                        root=self.root, timings=None, with_ram=True, cache_dir=self.cache)
        self.assertEqual(plain[2][1], {"/usr/bin/gedit": "gedit"})
        self.assertEqual(cached[2][1], plain[2][1])

    def test_apt_reader_is_asked_once_then_never(self):
        first = self.scan()
        self.assertEqual(len(self.reads), 1)
        second = self.scan()
        self.assertEqual(len(self.reads), 1)
        self.assertEqual(second.sources.apt_views, first.sources.apt_views)
        self.assertEqual(inventory.scan_output(second, None, []), inventory.scan_output(first, None, []))

    def test_apt_views_equal_with_and_without_the_cache(self):
        plain = self.scan(cache=False)
        self.scan()
        cached = self.scan()
        self.assertEqual(cached.sources.apt_views, plain.sources.apt_views)
        self.assertEqual(cached.sources.apt_origins, plain.sources.apt_origins)

    def test_a_changed_lists_folder_asks_apt_again(self):
        self.scan()
        (self.root / "var/lib/apt/lists").mkdir(parents=True, exist_ok=True)
        (self.root / "var/lib/apt/lists/new_Packages").write_text("x")
        self.scan()
        self.assertEqual(len(self.reads), 2)

    def test_a_name_without_a_view_is_not_asked_again(self):
        def reader(names):
            self.reads.append(list(names))
            views = self.reader(names)
            views.pop("bash", None)  # no candidate
            return views

        first = self.scan(apt_reader=reader)
        self.assertNotIn("bash", first.sources.apt_views)
        self.scan(apt_reader=reader)
        self.assertEqual(len(self.reads), 1)
        stored = scan_cache.load(self.cache / "apt-views.json", scan_cache.apt_key(self.root, ENVIRON))
        self.assertIsNone(stored["bash"])

    def test_a_new_package_asks_apt_for_the_full_list_once(self):
        self.scan()
        run = lambda args: (self.base(args) + "zzznew\tzzznew\t1\tamd64\t1\t\toptional\tmisc\tinstalled\tx\n"
                            if args[:2] == ["dpkg-query", "-W"] else self.run_dpkg(args))
        self.scan(run=run)
        self.assertEqual(len(self.reads), 2)
        self.assertIn("zzznew", self.reads[1])
        self.assertEqual(self.reads[1], sorted(self.reads[1]))
        self.assertGreater(len(self.reads[1]), 100)

    def test_apt_view_survives_the_round_trip_exactly(self):
        self.scan()
        stored = scan_cache.load(self.cache / "apt-views.json", scan_cache.apt_key(self.root, ENVIRON))
        original = self.reader(sorted(stored))
        for name, data in stored.items():
            self.assertEqual(aptview.AptView(**data), original[name])

    def test_a_failing_apt_reader_saves_nothing_and_is_an_error(self):
        def broken(names):
            raise aptview.AptUnavailable("no cache")

        inv = self.scan(apt_reader=broken)
        self.assertIn("apt", inv.errors)
        self.assertFalse((self.cache / "apt-views.json").exists())

    def test_a_corrupt_cached_view_is_read_again(self):
        self.scan()
        path = self.cache / "apt-views.json"
        data = json.loads(path.read_text())
        data["data"]["bash"] = {"nonsense": 1}
        path.write_text(json.dumps(data))
        inv = self.scan()
        self.assertEqual(len(self.reads), 2)
        self.assertNotIn("apt", inv.errors)

    def test_cached_steps_still_record_their_seconds(self):
        self.scan()
        timings = {}
        self.scan(timings=timings)
        self.assertIn("owners", timings)
        self.assertIn("apt", timings)

    def test_without_cache_dir_nothing_is_read_or_written(self):
        with tempfile.TemporaryDirectory() as xdg:
            with mock.patch.dict(os.environ, {"XDG_CACHE_HOME": xdg}):
                self.scan(cache=False)
                self.scan(cache=False)
                sources, _ = inventory.collect_sources(
                    catalog=load_catalog(APP_DATA / "catalog.json", recipe_dir=None), home=self.root / "home",
                    environ={}, run=self.run_dpkg, apt_reader=self.read_apt, root=self.root)
            self.assertEqual(list(Path(xdg).iterdir()), [])
        self.assertFalse(self.cache.exists())
        self.assertEqual(len(self.reads), 3)  # every scan read apt

    def test_the_cache_is_written_from_the_main_thread_only(self):
        threads = []
        real = scan_cache.save
        with mock.patch.object(scan_cache, "save", side_effect=lambda *a: (threads.append(threading.current_thread()),
                                                                           real(*a))):
            self.scan()
        self.assertEqual(len(threads), 2)
        self.assertEqual({t for t in threads}, {threading.main_thread()})

    def test_a_scan_with_nothing_new_writes_nothing(self):
        self.scan()
        with mock.patch.object(scan_cache, "save") as save:
            self.scan()
        save.assert_not_called()

    def test_main_gives_the_real_scan_the_cache_folder(self):
        env = {"CARAMOS_APP_CENTER_DATA": str(APP_DATA), "XDG_CACHE_HOME": self.tmp.name}
        inv = scan_fixture()
        with (mock.patch.dict(os.environ, env), mock.patch.object(inventory, "scan", return_value=inv) as scan,
              mock.patch.object(inventory, "_lower_priority"), contextlib.redirect_stdout(io.StringIO())):
            self.assertEqual(inventory.main([]), 0)
        self.assertEqual(scan.call_args.kwargs["cache_dir"], Path(self.tmp.name) / "caramos-app-center")

    def test_apt_sizes_mode_never_uses_the_cache(self):
        with tempfile.TemporaryDirectory() as xdg, mock.patch.dict(os.environ, {"XDG_CACHE_HOME": xdg}):
            with (mock.patch.object(inventory, "_lower_priority"), contextlib.redirect_stdout(io.StringIO())):
                inventory.main(["--apt-sizes", "bash"], apt_reader=lambda names: {})
            self.assertEqual(list(Path(xdg).iterdir()), [])


if __name__ == "__main__":
    unittest.main()
