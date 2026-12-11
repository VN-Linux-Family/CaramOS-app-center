"""apt_apps: the Ubuntu archive's AppStream data (DEP-11) as apps for Find apps."""

import gzip
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path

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
        self.assertEqual([a.package for a in apt_apps.load(self.cache, [self.lists])], ["gparted"])
        saved = json.loads((self.cache / apt_apps.CACHE_NAME).read_text())
        self.assertEqual(saved["apps"][0]["package"], "gparted")
        # The cache answers while the file is the same: a changed cache entry shows it was read from there.
        saved["apps"][0]["names"]["C"] = "From the cache"
        (self.cache / apt_apps.CACHE_NAME).write_text(json.dumps(saved))
        self.assertEqual(apt_apps.load(self.cache, [self.lists])[0].names["C"], "From the cache")
        write_part(self.lists, "noble_universe", GPARTED, TIMESHIFT)
        os.utime(part, (1, 1))
        self.assertEqual([a.package for a in apt_apps.load(self.cache, [self.lists])], ["gparted", "timeshift"])

    def test_no_files_no_apps(self):
        self.assertEqual(apt_apps.load(self.cache, [self.lists]), [])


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
