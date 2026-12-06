import json
import os
import stat
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from caramos_app_center import scan_cache


def touch(path: Path, text: str = "x") -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    return path


class KeyTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        touch(self.root / "var/lib/dpkg/status", "a")
        (self.root / "var/lib/dpkg/info").mkdir(parents=True, exist_ok=True)
        (self.root / "var/lib/dpkg/updates").mkdir(parents=True, exist_ok=True)
        (self.root / "var/lib/apt/lists").mkdir(parents=True, exist_ok=True)
        touch(self.root / "etc/apt/sources.list.d/a.sources")
        # Put every mtime in the past, so a later change in a test always moves it (no same-tick collisions).
        past = time.time() - 60
        for path in [self.root, *self.root.rglob("*")]:
            os.utime(path, (past, past))

    def test_keys_stay_equal_when_nothing_changes(self):
        self.assertEqual(scan_cache.dpkg_key(self.root), scan_cache.dpkg_key(self.root))
        self.assertEqual(scan_cache.apt_key(self.root, {}), scan_cache.apt_key(self.root, {}))

    def test_keys_are_plain_json(self):
        key = scan_cache.apt_key(self.root, {})
        self.assertEqual(json.loads(json.dumps(key)), key)

    def test_status_rewritten_changes_both_keys(self):
        before, apt_before = scan_cache.dpkg_key(self.root), scan_cache.apt_key(self.root, {})
        status = self.root / "var/lib/dpkg/status"
        new = touch(self.root / "var/lib/dpkg/status-new", "a")  # same size, new inode
        os.replace(new, status)
        self.assertNotEqual(scan_cache.dpkg_key(self.root), before)
        self.assertNotEqual(scan_cache.apt_key(self.root, {}), apt_before)

    def test_status_content_of_other_size_changes_key(self):
        before = scan_cache.dpkg_key(self.root)
        (self.root / "var/lib/dpkg/status").write_text("longer")
        self.assertNotEqual(scan_cache.dpkg_key(self.root), before)

    def test_file_added_to_info_changes_dpkg_key(self):
        before = scan_cache.dpkg_key(self.root)
        touch(self.root / "var/lib/dpkg/info/foo.list")
        self.assertNotEqual(scan_cache.dpkg_key(self.root), before)

    def test_diversions_and_updates_dir_change_dpkg_key(self):
        before = scan_cache.dpkg_key(self.root)
        touch(self.root / "var/lib/dpkg/diversions", "d")
        after = scan_cache.dpkg_key(self.root)
        self.assertNotEqual(after, before)
        touch(self.root / "var/lib/dpkg/updates/0001")
        self.assertNotEqual(scan_cache.dpkg_key(self.root), after)

    def test_list_renamed_into_lists_changes_apt_key_only(self):
        before, dpkg_before = scan_cache.apt_key(self.root, {}), scan_cache.dpkg_key(self.root)
        new = touch(self.root / "var/lib/apt/lists-partial", "l")
        os.replace(new, self.root / "var/lib/apt/lists/x_Packages")
        self.assertNotEqual(scan_cache.apt_key(self.root, {}), before)
        self.assertEqual(scan_cache.dpkg_key(self.root), dpkg_before)

    def test_apt_config_changes_change_apt_key(self):
        for relative in ("etc/apt/sources.list.d/b.sources", "etc/apt/preferences.d/p", "etc/apt/apt.conf.d/10x",
                         "etc/apt/sources.list", "etc/apt/preferences", "etc/apt/apt.conf", "var/lib/dpkg/arch"):
            before = scan_cache.apt_key(self.root, {})
            touch(self.root / relative, "1")
            self.assertNotEqual(scan_cache.apt_key(self.root, {}), before, relative)

    def test_sources_list_d_file_edit_changes_apt_key(self):
        before = scan_cache.apt_key(self.root, {})
        (self.root / "etc/apt/sources.list.d/a.sources").write_text("longer text")
        self.assertNotEqual(scan_cache.apt_key(self.root, {}), before)

    def test_language_and_apt_config_environment_change_apt_key_only(self):
        before = scan_cache.apt_key(self.root, {})
        for name in ("LANGUAGE", "LC_ALL", "LC_MESSAGES", "LANG", "APT_CONFIG"):
            self.assertNotEqual(scan_cache.apt_key(self.root, {name: "vi_VN.UTF-8"}), before, name)
        self.assertEqual(scan_cache.apt_key(self.root, {"HOME": "/x", "PATH": "/bin"}), before)
        self.assertEqual(scan_cache.dpkg_key(self.root), before[:4])

    def test_missing_paths_give_none_without_error(self):
        empty = self.root / "empty"
        empty.mkdir()
        key = scan_cache.apt_key(empty, {})
        self.assertIn(None, key)
        self.assertEqual(scan_cache.dpkg_key(empty), [None, None, None, None])
        self.assertEqual(key[4:], [None, None, None, None, None, None, None, None, [""] * 5])

    def test_missing_preferences_is_none(self):
        # arch, lists, sources.list, preferences, sources.list.d, preferences.d, apt.conf.d, apt.conf, environment
        key = scan_cache.apt_key(self.root, {})
        self.assertEqual(key[4:], [None, mock.ANY, None, None, mock.ANY, None, None, None, [""] * 5])
        self.assertIsInstance(key[5], int)
        self.assertEqual(key[8][0][0], "a.sources")


class StoreTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dir = Path(self.tmp.name)
        self.path = self.dir / "cache" / "owners.json"
        self.key = [[1, 2, 3], None, "s"]

    def test_round_trip(self):
        scan_cache.save(self.path, self.key, {"/usr/bin/x": "x", "/y": ""})
        self.assertEqual(scan_cache.load(self.path, self.key), {"/usr/bin/x": "x", "/y": ""})

    def test_tuple_key_matches_its_list_form(self):
        scan_cache.save(self.path, [(1, 2), None], {"a": "b"})
        self.assertEqual(scan_cache.load(self.path, [[1, 2], None]), {"a": "b"})
        self.assertEqual(scan_cache.load(self.path, [(1, 2), None]), {"a": "b"})

    def test_created_directory_is_private(self):
        scan_cache.save(self.path, self.key, {})
        self.assertEqual(stat.S_IMODE(self.path.parent.stat().st_mode), 0o700)

    def test_missing_file_gives_empty(self):
        self.assertEqual(scan_cache.load(self.path, self.key), {})

    def test_bad_files_give_empty(self):
        self.path.parent.mkdir()
        for text in ("{not json", "[]", "null", json.dumps({"version": 2, "key": self.key, "data": {"a": "b"}}),
                     json.dumps({"version": 1, "key": [0], "data": {"a": "b"}}),
                     json.dumps({"version": 1, "key": self.key, "data": ["a"]}),
                     json.dumps({"version": 1, "key": self.key}), "\xff"):
            self.path.write_text(text)
            self.assertEqual(scan_cache.load(self.path, self.key), {}, text)

    def test_a_file_over_the_size_limit_is_ignored(self):
        scan_cache.save(self.path, self.key, {"a": "b"})
        self.assertEqual(scan_cache.load(self.path, self.key), {"a": "b"})
        with mock.patch.object(scan_cache, "MAX_BYTES", self.path.stat().st_size - 1):
            self.assertEqual(scan_cache.load(self.path, self.key), {})
        big = {f"/usr/share/x{i}": "p" * 40 for i in range(60_000)}
        scan_cache.save(self.path, self.key, big)
        self.assertGreater(self.path.stat().st_size, 2_000_000)
        self.assertEqual(scan_cache.load(self.path, self.key), {})

    def test_unreadable_gives_empty(self):
        self.path.parent.mkdir()
        self.path.write_bytes(b"\xff\xfe\x00")
        self.assertEqual(scan_cache.load(self.path, self.key), {})
        self.assertEqual(scan_cache.load(self.dir, self.key), {})  # a directory

    def test_save_into_read_only_directory_does_not_raise(self):
        self.path.parent.mkdir()
        self.path.parent.chmod(0o500)
        self.addCleanup(self.path.parent.chmod, 0o700)
        scan_cache.save(self.path, self.key, {"a": "b"})
        scan_cache.save(self.dir / "file" / "x.json", self.key, {})  # parent cannot be made if a file is in the way
        (self.dir / "f").write_text("")
        scan_cache.save(self.dir / "f" / "x.json", self.key, {})

    def test_failed_replace_leaves_old_file_and_no_partial_file(self):
        scan_cache.save(self.path, self.key, {"old": "1"})
        with mock.patch.object(os, "replace", side_effect=OSError("disk")):
            scan_cache.save(self.path, self.key, {"new": "2"})
        self.assertEqual(scan_cache.load(self.path, self.key), {"old": "1"})
        self.assertEqual(sorted(p.name for p in self.path.parent.iterdir()), ["owners.json"])

    def test_failed_write_leaves_no_temporary_file(self):
        with mock.patch.object(os, "fdopen", side_effect=OSError("full")):
            scan_cache.save(self.path, self.key, {"new": "2"})
        self.assertEqual(list(self.path.parent.iterdir()), [])

    def test_save_replaces_a_stale_key(self):
        scan_cache.save(self.path, self.key, {"a": "1"})
        scan_cache.save(self.path, [9], {"b": "2"})
        self.assertEqual(scan_cache.load(self.path, self.key), {})
        self.assertEqual(scan_cache.load(self.path, [9]), {"b": "2"})


if __name__ == "__main__":
    unittest.main()
