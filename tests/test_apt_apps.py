"""apt_apps: the Ubuntu archive's AppStream data (DEP-11) as apps for Find apps."""

import gzip
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "usr/lib/python3/dist-packages"))

from caramos_app_center import apt_apps  # noqa: E402

HEADER = """---
File: DEP-11
Version: '0.14'
Origin: ubuntu-noble-universe
MediaBaseUrl: https://appstream.ubuntu.com/media/noble
"""

GPARTED = """---
Type: desktop-application
ID: gparted.desktop
Package: gparted
Name:
  C: GParted
  vi: Ứng dụng hiệu chỉnh phân vùng GParted
Summary:
  C: Create, reorganize, and delete partitions
  vi: Tạo, sắp xếp lại và xóa phân vùng
Description:
  C: <p>GParted is a free partition manager.</p><ul><li>Resize</li><li>Copy</li></ul>
Keywords:
  C:
  - partition
  - disk
Url:
  homepage: https://gparted.org/
ProjectLicense: GPL-2.0+
Launchable:
  desktop-id:
  - gparted.desktop
Icon:
  stock: gparted
  remote:
  - url: g/gp/gparted.desktop/abc/icons/64x64/gparted_gparted.png
    width: 64
    height: 64
  - url: g/gp/gparted.desktop/abc/icons/128x128/gparted_gparted.png
    width: 128
    height: 128
Screenshots:
- default: true
  source-image:
    url: g/gp/gparted.desktop/abc/screenshots/source/image-1.png
    width: 800
    height: 600
"""

FIREFOX = """---
Type: desktop-application
ID: firefox.desktop
Package: firefox
Name:
  C: Firefox Web Browser
Summary:
  C: Browse the World Wide Web
"""

TIMESHIFT = """---
Type: desktop-application
ID: timeshift-gtk.desktop
Package: timeshift
Name:
  C: Timeshift
Summary:
  C: System restore utility
Icon:
  stock: timeshift
"""

LIBRARY = """---
Type: desktop-addon
ID: some.addon
Package: some-addon
Name:
  C: Addon
"""

BAD = """---
Type: desktop-application
ID: evil.desktop
Package: "../evil"
Name:
  C: Evil
"""


def write_part(directory: Path, name: str, *components: str) -> Path:
    path = directory / f"archive.ubuntu.com_ubuntu_dists_{name}_dep11_Components-amd64.yml.gz"
    with gzip.open(path, "wt", encoding="utf-8") as handle:
        handle.write(HEADER + "".join(components))
    return path


class ParseTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def test_an_application_with_its_names_icon_and_screenshots(self):
        write_part(self.dir, "noble_universe", GPARTED, LIBRARY, BAD)
        apps = apt_apps.read_file(apt_apps.source_files([self.dir])[0])
        self.assertEqual([app.package for app in apps], ["gparted"])
        app = apps[0]
        self.assertEqual(app.name("vi_VN.UTF-8"), "Ứng dụng hiệu chỉnh phân vùng GParted")
        self.assertEqual(app.name("en_US.UTF-8"), "GParted")
        self.assertEqual(app.summary("vi"), "Tạo, sắp xếp lại và xóa phân vùng")
        self.assertEqual(app.desktop_id, "gparted.desktop")
        self.assertEqual(app.icon_url, "https://appstream.ubuntu.com/media/noble/g/gp/gparted.desktop/abc/icons/128x128/"
                                       "gparted_gparted.png")
        self.assertEqual(app.icon_name, "gparted")
        self.assertEqual(app.screenshots, ("https://appstream.ubuntu.com/media/noble/g/gp/gparted.desktop/abc/"
                                           "screenshots/source/image-1.png",))
        self.assertEqual(app.description("en"), "GParted is a free partition manager.\n• Resize\n• Copy")
        self.assertEqual(app.homepage, "https://gparted.org/")

    def test_media_only_from_the_archive_media_server(self):
        self.assertEqual(apt_apps._https_media("https://evil.example/media", "a.png"), "")
        self.assertEqual(apt_apps._https_media("http://appstream.ubuntu.com/media", "a.png"), "")
        self.assertEqual(apt_apps._https_media("https://appstream.ubuntu.com/media", "../a.png"), "")


class LoadTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        self.lists, self.cache = root / "lists", root / "cache"
        self.lists.mkdir()

    def tearDown(self):
        self.tmp.cleanup()

    def test_kept_in_the_cache_until_apt_changes_a_file(self):
        part = write_part(self.lists, "noble_universe", GPARTED)
        self.assertEqual([a.package for a in apt_apps.load(self.cache, [self.lists], lang="vi")], ["gparted"])
        cache = self.cache / apt_apps.cache_name("vi")
        lines = cache.read_bytes().split(b"\n")
        listed = json.loads(lines[1])
        self.assertEqual(listed["apps"][0]["package"], "gparted")
        # The cache answers while the file is the same: a changed cache entry shows it was read from there.
        listed["apps"][0]["names"]["C"] = "From the cache"
        cache.write_bytes(b"\n".join([lines[0], json.dumps(listed).encode()]))
        self.assertEqual(apt_apps.load(self.cache, [self.lists], lang="vi")[0].names["C"], "From the cache")
        write_part(self.lists, "noble_universe", GPARTED, TIMESHIFT)
        os.utime(part, (1, 1))
        self.assertEqual([a.package for a in apt_apps.load(self.cache, [self.lists], lang="vi")],
                         ["gparted", "timeshift"])

    def test_only_the_texts_of_the_language_stay_in_memory(self):
        """Owner 13/12: the list kept for searching holds what a search and a tile need, in the person's language
        (with the app's own name, C, and English); an app's page reads the rest from the cache when it opens."""

        write_part(self.lists, "noble_universe", GPARTED.replace("  vi: Tạo", "  fr: Créer\n  vi: Tạo"))
        gparted = apt_apps.load(self.cache, [self.lists], lang="vi")[0]
        self.assertEqual({"C", "vi"}, set(gparted.names) | set(gparted.summaries))
        self.assertEqual(gparted.name("vi_VN.UTF-8"), "Ứng dụng hiệu chỉnh phân vùng GParted")
        self.assertEqual((gparted.descriptions, gparted.screenshots, gparted.homepage), ({}, (), ""))
        full = apt_apps.details(gparted)
        self.assertEqual(full.description("vi"), "GParted is a free partition manager.\n• Resize\n• Copy")
        self.assertEqual(full.homepage, "https://gparted.org/")
        self.assertEqual(len(full.screenshots), 1)
        self.assertEqual(full.license, "GPL-2.0+")
        english = apt_apps.load(self.cache, [self.lists], lang="en")[0]
        self.assertEqual({"C"}, set(english.names))
        self.assertEqual(english.name("en"), "GParted")

    def test_the_archive_is_read_in_another_process(self):
        """Reading the archive's files takes seconds and leaves tens of MB behind in the process that did it: the
        App Center has a short-lived process do it and reads only the result."""

        write_part(self.lists, "noble_universe", GPARTED)
        with mock.patch.object(apt_apps, "read_file", side_effect=AssertionError("read in the App Center")):
            self.assertEqual([a.package for a in apt_apps.load(self.cache, [self.lists], lang="vi")], ["gparted"])

    def test_details_of_a_rewritten_cache_are_left_out(self):
        write_part(self.lists, "noble_universe", GPARTED)
        gparted = apt_apps.load(self.cache, [self.lists], lang="vi")[0]
        (self.cache / apt_apps.cache_name("vi")).write_text("{}\n{}\n", encoding="utf-8")
        self.assertEqual(apt_apps.details(gparted), gparted)

    def test_the_old_cache_goes(self):
        (self.cache).mkdir()
        (self.cache / "apt-apps-1.json").write_text("{}", encoding="utf-8")
        write_part(self.lists, "noble_universe", GPARTED)
        apt_apps.load(self.cache, [self.lists], lang="vi")
        self.assertFalse((self.cache / "apt-apps-1.json").exists())

    def test_no_files_no_apps(self):
        self.assertEqual(apt_apps.load(self.cache, [self.lists], lang="vi"), [])


class MatchTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        directory = Path(cls.tmp.name)
        write_part(directory, "noble_universe", GPARTED, FIREFOX, TIMESHIFT)
        cls.apps = apt_apps.read_file(apt_apps.source_files([directory])[0])

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def found(self, query, lang="vi_VN.UTF-8", **kwargs):
        return [app.package for app in apt_apps.matches(self.apps, query, lang, **kwargs)]

    def test_by_name_keyword_or_summary_without_accents(self):
        self.assertEqual(self.found("gparted"), ["gparted"])
        self.assertEqual(self.found("phan vung"), ["gparted"])
        self.assertEqual(self.found("partition", "en"), ["gparted"])
        self.assertEqual(self.found("restore", "en"), ["timeshift"])
        self.assertEqual(self.found(""), [])

    def test_query_words_start_words(self):
        self.assertEqual(self.found("phan vung"), ["gparted"])
        self.assertEqual(self.found("art"), [])   # inside "GParted", "partition": not the start of a word

    def test_own_name_when_the_translation_drops_it(self):
        boxes = apt_apps.AptApp(package="gnome-boxes", desktop_id="", names={"C": "Boxes", "vi": "Máy"}, summaries={},
                                descriptions={}, keywords={}, icon_url="", icon_name="", homepage="", license="",
                                developer="", screenshots=())
        self.assertEqual(boxes.name("vi_VN.UTF-8"), "Boxes")
        self.assertEqual(self.apps[0].name("vi"), "Ứng dụng hiệu chỉnh phân vùng GParted")

    def test_snap_stand_ins_and_catalog_packages_are_left_out(self):
        self.assertEqual(self.found("firefox"), [])
        self.assertEqual(self.found("timeshift", skip=frozenset({"timeshift"})), [])


if __name__ == "__main__":
    unittest.main()
