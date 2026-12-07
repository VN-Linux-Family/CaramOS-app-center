import json
import re
import tempfile
import unittest
import urllib.error
from dataclasses import replace
from pathlib import Path

from caramos_app_center import inventory, rowmodel, updates, zalo_release
from caramos_app_center.aptview import AptView
from caramos_app_center.classify import ZALO_APPIMAGE
from caramos_app_center.model import Entry, Kind, Origin, Tab, UpdateInfo, entry_from_dict, entry_to_dict
from caramos_app_center.protected import load_protected

ROOT = Path(__file__).resolve().parents[1]
APP_DATA = ROOT / "usr" / "share" / "caramos-app-center"
RELEASES = json.loads((ROOT / "tests/data/api/zalo-releases.json").read_text(encoding="utf-8"))
PROTECTED = load_protected(APP_DATA / "protected.json")
SCAN = ROOT / "tests/data/inventory/cinnamon/scan.json"


def view(installed, candidate, held=False, size=1000):
    return AptView(installed, candidate, "distro", size, held, "")


def entry(entry_id, name, packages=(), tab=Tab.YOURS, **fields):
    return Entry(id=entry_id, name=name, kind=Kind.APP, tab=tab, section="windows", origin=Origin.DISTRO,
                 packages=tuple(packages), **fields)


class OnlineCacheTests(unittest.TestCase):
    """The online time and the Flatpak check time in the cache file (R2, R5): each reader survives a missing, corrupt
    or old file."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.cache = Path(self.tmp.name) / "caramos-app-center" / "updates.json"

    def test_round_trip_next_to_the_other_sections(self):
        updates.save_flatpak(self.cache, {("system", "org.x.App"): "1"}, 100.0)
        updates.save_online(self.cache, 250.5)
        self.assertEqual((updates.online_checked(self.cache), updates.flatpak_checked(self.cache)), (250.5, 100.0))
        self.assertEqual(updates.flatpak_cached(self.cache), {("system", "org.x.App"): "1"})

    def test_missing_corrupt_and_old_files_read_as_never(self):
        self.assertEqual((updates.online_checked(self.cache), updates.flatpak_checked(self.cache)), (None, None))
        self.cache.parent.mkdir(parents=True)
        for text in ("{not json", "[]", '{"online": 5, "flatpak": "x"}', '{"online": {"checked": "soon"}}',
                     '{"online": {"checked": true}}', '{"zalo": {"checked": 1}}'):
            with self.subTest(text):
                self.cache.write_text(text, encoding="utf-8")
                self.assertEqual((updates.online_checked(self.cache), updates.flatpak_checked(self.cache)),
                                 (None, None))


class ZaloReleaseTests(unittest.TestCase):
    def test_asset_rule_matches_recipe(self):
        text = (APP_DATA / "recipes" / "zalo-full").read_text(encoding="utf-8")
        pattern = re.search(r'^ASSET = re\.compile\(r"(.+)"\)$', text, re.M).group(1)
        self.assertEqual(zalo_release.ASSET_RE.pattern, pattern)
        api = re.search(r'^API_URL = f"(.+)"$', text, re.M).group(1)
        self.assertEqual(api.replace("{REPOSITORY}", zalo_release.REPOSITORY), zalo_release.API_URL)

    def test_latest_tag_from_fixture(self):
        self.assertEqual(zalo_release.latest_tag(RELEASES), "26.11.20")
        self.assertEqual(zalo_release.tag_version("v26.10.11"), "26.10.11")
        self.assertEqual(zalo_release.tag_version("26.11.20"), "26.11.20")

    def test_drafts_and_releases_without_the_build_are_skipped(self):
        asset = {"name": "Zalo-26.12.1+ZaDark-26.3-abcdef0-x86_64.AppImage", "size": 5}
        releases = [{"tag_name": "26.12.2", "draft": True, "assets": [asset]},
                    {"tag_name": "26.12.1b", "assets": []},
                    {"tag_name": "v26.12.1", "assets": [asset]}]
        self.assertEqual(zalo_release.latest_tag(releases), "v26.12.1")
        self.assertIsNone(zalo_release.latest_tag([]))
        self.assertIsNone(zalo_release.latest_tag("not a list"))


class ZaloUpdateTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.cache = Path(self.tmp.name) / "cache" / updates.UPDATES_CACHE
        self.state = {"flavour": "full", "tag": "v26.10.11"}

    def test_fetches_and_reports_a_newer_release(self):
        info = updates.zalo_update(self.state, self.cache, 1000.0, lambda: RELEASES)
        self.assertEqual(info, UpdateInfo("26.10.11", "26.11.20", 180084143, "zalo"))
        self.assertTrue(self.cache.is_file())

    def test_same_tag_is_no_update(self):
        state = {"flavour": "full", "tag": "v26.11.20"}
        self.assertIsNone(updates.zalo_update(state, self.cache, 1000.0, lambda: RELEASES))

    def test_not_installed_never_fetches(self):
        def fetch():
            raise AssertionError("must not fetch")

        self.assertIsNone(updates.zalo_update(None, self.cache, 1000.0, fetch))
        self.assertIsNone(updates.zalo_update({"flavour": "full"}, self.cache, 1000.0, fetch))

    def test_cache_fresh_skips_fetch(self):
        updates.zalo_update(self.state, self.cache, 1000.0, lambda: RELEASES)

        def fetch():
            raise AssertionError("fetched within 6 h")

        info = updates.zalo_update(self.state, self.cache, 1000.0 + updates.ZALO_CHECK_INTERVAL - 1, fetch)
        self.assertEqual(info.new, "26.11.20")
        self.assertEqual(updates.zalo_cached(self.state, self.cache).new, "26.11.20")

    def test_stale_cache_fetches_again(self):
        updates.zalo_update(self.state, self.cache, 1000.0, lambda: RELEASES)
        calls = []
        updates.zalo_update(self.state, self.cache, 1000.0 + updates.ZALO_CHECK_INTERVAL + 1,
                            lambda: calls.append(1) or RELEASES)
        self.assertEqual(calls, [1])

    def test_rate_limit_keeps_cache_and_waits_before_asking_again(self):
        updates.zalo_update(self.state, self.cache, 1000.0, lambda: RELEASES)
        calls = []

        def limited():
            calls.append(1)
            raise urllib.error.HTTPError("https://api.github.com", 403, "rate limit", {}, None)

        later = 1000.0 + updates.ZALO_CHECK_INTERVAL + 1
        self.assertEqual(updates.zalo_update(self.state, self.cache, later, limited).new, "26.11.20")
        self.assertEqual(updates.zalo_update(self.state, self.cache, later + 60, limited).new, "26.11.20")
        self.assertEqual(calls, [1])  # the failed ask counts: a 30-PC lab must not hammer a rate-limited API

    def test_network_error_without_cache_gives_none(self):
        def down():
            raise OSError("offline")

        self.assertIsNone(updates.zalo_update(self.state, self.cache, 1000.0, down))

    def test_answer_without_the_build_keeps_the_cached_tag(self):
        updates.zalo_update(self.state, self.cache, 1000.0, lambda: RELEASES)
        info = updates.zalo_update(self.state, self.cache, 1000.0 + updates.ZALO_CHECK_INTERVAL + 1, lambda: [])
        self.assertEqual(info.new, "26.11.20")

    def test_broken_cache_file_is_ignored(self):
        self.cache.parent.mkdir(parents=True)
        self.cache.write_text("{not json")
        self.assertEqual(updates.zalo_update(self.state, self.cache, 1.0, lambda: RELEASES).new, "26.11.20")

    def test_cache_dir(self):
        home = Path("/home/u")
        self.assertEqual(updates.cache_dir(home, {}), home / ".cache" / "caramos-app-center")
        self.assertEqual(updates.cache_dir(home, {"XDG_CACHE_HOME": "/x"}), Path("/x/caramos-app-center"))
        self.assertEqual(updates.cache_dir(home, {"XDG_CACHE_HOME": ""}), home / ".cache" / "caramos-app-center")

    def test_flatpak_result_is_cached_and_shares_the_file_with_zalo(self):
        updates.zalo_update(self.state, self.cache, 1000.0, lambda: RELEASES)
        updates.save_flatpak(self.cache, {("system", "org.x.App"): "2.0"}, 1000.0)
        self.assertEqual(updates.flatpak_cached(self.cache), {("system", "org.x.App"): "2.0"})
        self.assertEqual(updates.zalo_cached(self.state, self.cache).new, "26.11.20")
        self.assertEqual(updates.flatpak_cached(Path(self.tmp.name) / "none.json"), {})


class AptUpdatesTests(unittest.TestCase):
    def test_apt_updates_exclude_kernel_and_nvidia(self):
        views = {"nginx": view("1.24", "1.26"), "linux-image-generic": view("6.8.0.1", "6.8.0.2"),
                 "nvidia-driver-580": view("580.1", "580.2"), "libnvidia-gl-580": view("580.1", "580.2"),
                 "vim": view("2:9.1.1", "2:9.1.1")}
        found = updates.apt_updates(views, PROTECTED)
        self.assertEqual(list(found.updates), ["nginx"])
        self.assertEqual(found.updates["nginx"], UpdateInfo("1.24", "1.26", 1000, "apt"))
        self.assertEqual(found.excluded, ["libnvidia-gl-580", "linux-image-generic", "nvidia-driver-580"])
        self.assertEqual(found.update_center, [])

    def test_held_packages_not_offered(self):
        found = updates.apt_updates({"nginx": view("1.24", "1.26", held=True)}, PROTECTED)
        self.assertEqual((found.updates, found.excluded), ({}, []))

    def test_older_or_missing_candidate_is_no_update(self):
        views = {"a": view("2.0", "1.0"), "b": view("", "1.0"), "c": view("1.0~rc1", "1.0")}
        self.assertEqual(list(updates.apt_updates(views, PROTECTED).updates), ["c"])

    def test_caramos_ota_goes_to_update_center_row(self):
        views = {"caramos-ota": view("1.5.4.4", "1.5.4.5"), "nginx-common": view("1", "2"),
                 "caramos-app-center": view("1.0", "1.0")}
        found = updates.apt_updates(views, PROTECTED)
        self.assertEqual(found.update_center, ["caramos-ota"])
        self.assertNotIn("caramos-ota", found.updates)
        self.assertEqual(found.excluded, [])
        entries = [entry("deb:nginx", "nginx", ["nginx-common"]),
                   entry("deb:caramos-ota", "CaramOS OTA", ["caramos-ota"], tab=Tab.SYSTEM)]
        grouped = updates.group_updates(entries, found, {}, None, checked_at="t", apt_lists_age_hours=1.0)
        self.assertTrue(grouped.caramos_update)
        self.assertEqual([e.id for e, _ in grouped.apps], ["deb:nginx"])
        self.assertEqual(grouped.system, [])
        self.assertEqual(updates.updates_count(grouped), 1)

    def test_debian_version_order(self):
        newer = updates.version_newer
        self.assertTrue(newer("1.0", "1.1"))
        self.assertTrue(newer("1.0~rc1", "1.0"))
        self.assertTrue(newer("1.9", "1.10"))
        self.assertTrue(newer("1:1.0", "2:0.1"))
        self.assertTrue(newer("2.39-0ubuntu8.5", "2.39-0ubuntu8.6"))
        self.assertTrue(newer("1.0", "1.0+b1"))
        self.assertFalse(newer("1.0", "1.0"))
        self.assertFalse(newer("1.0+b1", "1.0"))
        self.assertFalse(newer("1.1", "1.0"))


class GroupTests(unittest.TestCase):
    def apt(self, **versions):
        views = {name: view(old, new, size=size) for name, (old, new, size) in versions.items()}
        return updates.apt_updates(views, PROTECTED)

    def test_group_assigns_packages_to_entry(self):
        nginx = entry("deb:nginx", "nginx", ["nginx", "nginx-common"], version="1.24.0-2")
        found = self.apt(**{"nginx-common": ("1.24.0-2", "1.26.0-1", 300)})
        grouped = updates.group_updates([nginx], found, {}, None, checked_at="2026-12-05T12:00:00+07:00",
                                        apt_lists_age_hours=2.0)
        (row, info), = grouped.apps
        self.assertEqual(row.id, "deb:nginx")
        self.assertEqual(info, UpdateInfo("1.24.0", "1.26.0", 300, "apt", ("nginx-common",)))
        self.assertEqual(grouped.system, [])
        self.assertEqual(updates.packages_to_upgrade(nginx, found.updates), ["nginx-common"])
        self.assertEqual(grouped.checked_at, "2026-12-05T12:00:00+07:00")
        self.assertEqual(grouped.apt_lists_age_hours, 2.0)

    def test_several_packages_sum_their_download(self):
        nginx = entry("deb:nginx", "nginx", ["nginx", "nginx-common"], version="1.24.0")
        found = self.apt(nginx=("1.24.0", "1.26.0", 100), **{"nginx-common": ("1.24.0", "1.26.0", 50)})
        (_, info), = updates.group_updates([nginx], found, {}, None, checked_at="t",
                                           apt_lists_age_hours=None).apps
        self.assertEqual(info.download_bytes, 150)
        self.assertEqual(("nginx", "nginx-common"), info.packages)

    def test_system_rows_and_count(self):
        app = entry("deb:nginx", "nginx", ["nginx"])
        lib = entry("deb:libs", "Libraries", ["libfoo1"], tab=Tab.SYSTEM)
        found = self.apt(nginx=("1", "2", 10), libfoo1=("1.0-1", "1.1-1", 20), libbar2=("3", "4", 30))
        grouped = updates.group_updates([app, lib], found, {}, None, checked_at="t", apt_lists_age_hours=None)
        self.assertEqual(grouped.system, [("libbar2", "3", "4"), ("libfoo1", "1.0", "1.1")])
        self.assertEqual(grouped.system_download_bytes, 50)
        self.assertEqual(updates.updates_count(grouped), 2)
        none = updates.group_updates([app], self.apt(), {}, None, checked_at="t", apt_lists_age_hours=None)
        self.assertEqual(updates.updates_count(none), 0)
        self.assertFalse(none.caramos_update)

    def test_a_revision_only_update_shows_the_full_versions(self):
        libs = entry("deb:git", "Git", ["git"])
        found = self.apt(git=("1:2.43.0-1ubuntu7.4", "1:2.43.0-1ubuntu7.5", 5))
        (_, info), = updates.group_updates([libs], found, {}, None, checked_at="t", apt_lists_age_hours=None).apps
        self.assertEqual((info.current, info.new), ("1:2.43.0-1ubuntu7.4", "1:2.43.0-1ubuntu7.5"))

    def test_flatpak_and_zalo_rows(self):
        office = entry("catalog:onlyoffice", "ONLYOFFICE", flatpak_id="org.onlyoffice.desktopeditors",
                       flatpak_installation="system", version="10.0.0")
        user_app = entry("flatpak:org.x.App", "X", flatpak_id="org.x.App", flatpak_installation="user", version="1")
        zalo = entry("catalog:zalo-full", "Zalo", appimage=ZALO_APPIMAGE, catalog_id="zalo-full", version="26.10.11")
        flatpak = {("system", "org.onlyoffice.desktopeditors"): "10.1.0", ("system", "org.x.App"): "9"}
        zalo_info = UpdateInfo("26.10.11", "26.11.20", 180084143, "zalo")
        grouped = updates.group_updates([office, user_app, zalo], self.apt(), flatpak, zalo_info, checked_at="t",
                                        apt_lists_age_hours=None)
        rows = {e.id: info for e, info in grouped.apps}
        self.assertEqual(rows["catalog:onlyoffice"], UpdateInfo("10.0.0", "10.1.0", 0, "flatpak"))
        self.assertEqual(rows["catalog:zalo-full"], zalo_info)
        self.assertNotIn("flatpak:org.x.App", rows)  # installed in the user installation, update is for system

    def test_flatpak_update_with_an_empty_version_still_gives_a_row(self):
        app = entry("flatpak:org.x.App", "X", flatpak_id="org.x.App", flatpak_installation="system", version="1.0")
        grouped = updates.group_updates([app], self.apt(), {("system", "org.x.App"): ""}, None, checked_at="t",
                                        apt_lists_age_hours=None)
        self.assertEqual([(e.id, i) for e, i in grouped.apps], [("flatpak:org.x.App", UpdateInfo("1.0", "", 0, "flatpak"))])
        self.assertEqual(updates.view_from_dict(json.loads(json.dumps(updates.view_to_dict(grouped)))), grouped)
        self.assertEqual(updates.updates_count(grouped), 1)

    def test_flatpak_update_with_both_versions_empty_still_gives_a_row(self):
        app = entry("flatpak:org.x.App", "X", flatpak_id="org.x.App", flatpak_installation="system", version="")
        grouped = updates.group_updates([app], self.apt(), {("system", "org.x.App"): ""}, None, checked_at="t",
                                        apt_lists_age_hours=None)
        self.assertEqual([i for _, i in grouped.apps], [UpdateInfo("", "", 0, "flatpak")])

    def test_flatpak_same_nonempty_version_is_no_row(self):
        app = entry("flatpak:org.x.App", "X", flatpak_id="org.x.App", flatpak_installation="system", version="1.0")
        self.assertEqual(updates.group_updates([app], self.apt(), {("system", "org.x.App"): "1.0"}, None,
                                               checked_at="t", apt_lists_age_hours=None).apps, [])

    def test_system_tab_entries_never_get_app_rows(self):
        found = self.apt(libfoo1=("1", "2", 1))
        lib = entry("deb:libs", "Libraries", ["libfoo1"], tab=Tab.SYSTEM)
        self.assertEqual(updates.group_updates([lib], found, {}, None, checked_at="t",
                                               apt_lists_age_hours=None).apps, [])

    def test_refresh_needed(self):
        self.assertTrue(updates.refresh_needed(None))
        self.assertTrue(updates.refresh_needed(25))
        self.assertFalse(updates.refresh_needed(3))
        self.assertFalse(updates.refresh_needed(24))

    def test_online_failed_survives_the_round_trip_and_a_missing_key_reads_false(self):
        nginx = entry("deb:nginx", "nginx", ["nginx"], version="1.24.0")
        grouped = updates.group_updates([nginx], self.apt(), {}, None, checked_at="", apt_lists_age_hours=None,
                                        online_failed=True)
        data = json.loads(json.dumps(updates.view_to_dict(grouped)))
        self.assertTrue(data["online_failed"])
        self.assertEqual(updates.view_from_dict(data), grouped)
        del data["online_failed"]
        self.assertFalse(updates.view_from_dict(data).online_failed)
        self.assertFalse(updates.group_updates([], self.apt(), {}, None, checked_at="t",
                                               apt_lists_age_hours=None).online_failed)

    def test_view_json_round_trip(self):
        nginx = entry("deb:nginx", "nginx", ["nginx"], version="1.24.0")
        found = self.apt(nginx=("1.24.0", "1.26.0", 10), libx=("1", "2", 5))
        grouped = updates.group_updates([nginx], found, {}, None, checked_at="t", apt_lists_age_hours=1.5)
        data = json.loads(json.dumps(updates.view_to_dict(grouped)))
        self.assertEqual(updates.view_from_dict(data), grouped)


class UpgradePackagesTests(unittest.TestCase):
    """What an Update button hands the helper's pkg-upgrade (rowmodel.entry_steps over updates.upgrade_packages): only
    the packages of the entry's row that have a newer version and that the helper takes. A held package makes
    apt-get -y refuse the whole job, the helper refuses a kernel, a graphics driver or a package of the Update Center
    (no-upgrade), and a package that is up to date has nothing to upgrade."""

    def steps(self, packages, views, *, round_trip=False):
        app = entry("deb:app", "App", packages, version="1.0")
        view = updates.group_updates([app], updates.apt_updates(views, PROTECTED), {}, None, checked_at="t",
                                     apt_lists_age_hours=None)
        if round_trip:   # the scan's output, as the window reads it
            view = updates.view_from_dict(json.loads(json.dumps(updates.view_to_dict(view))))
        shown = replace(app, update=dict((e.id, info) for e, info in view.apps).get(app.id))
        if round_trip:
            shown = entry_from_dict(json.loads(json.dumps(entry_to_dict(shown))))
        return rowmodel.entry_steps(shown, "update", apt_updates=updates.upgrade_packages(view), plan=None)

    def test_only_the_rows_packages_that_the_helper_takes(self):
        newer = view("1.0", "2.0")
        for left_out, found in (("app-plugin", view("1.0", "2.0", held=True)),   # apt-get -y refuses held ones
                                ("linux-image-generic", view("6.8.0.1", "6.8.0.2")),   # the Update Manager's
                                ("nvidia-driver-580", view("580.1", "580.2")),   # Driver Check's
                                ("caramos-app-center", view("0.7.2", "1.0.0")),   # the Update Center's
                                ("app-doc", view("1.0", "1.0"))):   # up to date
            for round_trip in (False, True):
                with self.subTest(left_out=left_out, round_trip=round_trip):
                    views = {"app": newer, left_out: found}
                    self.assertEqual([("pkg-upgrade", ["app"])],
                                     self.steps(("app", left_out), views, round_trip=round_trip))

    def test_the_row_carries_its_packages(self):
        views = {"app": view("1.0", "2.0"), "app-data": view("1.0", "2.0"), "app-plugin": view("1.0", "2.0", held=True),
                 "nvidia-settings": view("580.1", "580.2"), "app-doc": view("1.0", "1.0")}
        app = entry("deb:app", "App", ["app", "app-data", "app-doc", "app-plugin", "nvidia-settings"])
        view_ = updates.group_updates([app], updates.apt_updates(views, PROTECTED), {}, None, checked_at="t",
                                      apt_lists_age_hours=None)
        (_row, info), = view_.apps
        self.assertEqual(("app", "app-data"), info.packages)
        self.assertEqual({"app": info, "app-data": info}, updates.upgrade_packages(view_))
        self.assertEqual(view_, updates.view_from_dict(json.loads(json.dumps(updates.view_to_dict(view_)))))
        shown = replace(app, update=info)
        self.assertEqual(shown, entry_from_dict(json.loads(json.dumps(entry_to_dict(shown)))))

    def test_flatpak_and_zalo_rows_send_no_package(self):
        office = entry("catalog:onlyoffice", "ONLYOFFICE", flatpak_id="org.onlyoffice.desktopeditors",
                       flatpak_installation="system", version="10.0.0")
        zalo = entry("catalog:zalo-full", "Zalo", appimage=ZALO_APPIMAGE, catalog_id="zalo-full", version="26.10.11")
        grouped = updates.group_updates([office, zalo], updates.apt_updates({}, PROTECTED),
                                        {("system", "org.onlyoffice.desktopeditors"): "10.1.0"},
                                        UpdateInfo("26.10.11", "26.11.20", 1, "zalo"), checked_at="t",
                                        apt_lists_age_hours=None)
        self.assertEqual([(), ()], [info.packages for _entry, info in grouped.apps])
        self.assertEqual({}, updates.upgrade_packages(grouped))

    def test_the_system_part_and_no_updates_step_send_nothing(self):
        lib = entry("deb:libs", "Libraries", ["libfoo1"], tab=Tab.SYSTEM)
        grouped = updates.group_updates([lib], updates.apt_updates({"libfoo1": view("1", "2")}, PROTECTED), {},
                                        None, checked_at="t", apt_lists_age_hours=None)
        self.assertEqual([("libfoo1", "1", "2")], grouped.system)
        self.assertEqual({}, updates.upgrade_packages(grouped))   # no entry of the System tab has an Update button
        self.assertEqual({}, updates.upgrade_packages(None))


class WithoutUpdatedTests(unittest.TestCase):
    def test_without_updated_drops_the_rows_and_the_count(self):
        rows = [(entry("deb:a", "A", ["a"]), UpdateInfo("1", "2", 10, "apt", ("a",))),
                (entry("deb:b", "B", ["b"]), UpdateInfo("1", "2", 10, "apt", ("b",)))]
        found = updates.UpdatesView(rows, [("libc6", "1", "2"), ("libcurl4t64", "1", "2")], 500, ["x"], True, "t", 1.0)
        self.assertEqual(3, updates.updates_count(found))
        gone = updates.without_updated(found, {"deb:a"})
        self.assertEqual(2, updates.updates_count(gone))
        self.assertEqual(["deb:b"], [e.id for e, _ in gone.apps])
        self.assertEqual((found.system, found.system_download_bytes), (gone.system, gone.system_download_bytes))
        self.assertEqual(replace(found, apps=gone.apps), gone)
        system = updates.without_updated(found, {"deb:a"}, system=True)
        self.assertEqual(1, updates.updates_count(system))
        self.assertEqual(([], 0), (system.system, system.system_download_bytes))
        self.assertEqual(found.excluded, system.excluded)


class WithUpdatesTests(unittest.TestCase):
    """Each entry carries the update the Updates page offers for it (ruling R59): the Update button of its row and of
    its page, and the "Có bản mới" filter, read entry.update."""

    def setUp(self):
        self.scanned, self.view, _recent = inventory.parse_scan_output(SCAN.read_text(encoding="utf-8"))

    @staticmethod
    def offered(scanned):
        return {e.id: e.update for e in scanned.entries if e.update is not None}

    def test_the_entries_of_the_app_rows_get_their_update_and_the_others_none(self):
        found = updates.with_updates(self.scanned, self.view)
        # Firefox and nginx-common have a newer version in the fixture (FAKE_OFFERS in inventory_fixture.py).
        self.assertEqual({"catalog:firefox": UpdateInfo("146.0.1", "147.0", 71_000_000, "apt", ("firefox",)),
                          "deb:nginx": UpdateInfo("1.24.0", "1.26.0", 240_000, "apt", ("nginx-common",))},
                         self.offered(found))
        self.assertEqual([e.id for e in self.scanned.entries], [e.id for e in found.entries])
        self.assertEqual((self.scanned.units, self.scanned.autostart, self.scanned.scanned_at),
                         (found.units, found.autostart, found.scanned_at))
        self.assertEqual({}, self.offered(self.scanned))   # the scan it was given stays as it was

    def test_a_kernel_or_a_driver_never_gets_one(self):
        kernel = next(e for e in self.scanned.entries if e.kind == Kind.KERNEL)
        driver = next(e for e in self.scanned.entries if e.kind == Kind.DRIVER)
        offer = UpdateInfo("1", "2", 10, "apt")
        found = updates.with_updates(self.scanned, replace(self.view, apps=[(kernel, offer), (driver, offer)]))
        self.assertEqual({}, self.offered(found))

    def test_an_update_no_longer_offered_is_cleared(self):
        before = updates.with_updates(self.scanned, self.view)
        self.assertEqual({}, self.offered(updates.with_updates(before, None)))   # a scan without its updates step
        firefox = replace(self.view, apps=[row for row in self.view.apps if row[0].id == "catalog:firefox"])
        self.assertEqual(["catalog:firefox"], list(self.offered(updates.with_updates(before, firefox))))


if __name__ == "__main__":
    unittest.main()
