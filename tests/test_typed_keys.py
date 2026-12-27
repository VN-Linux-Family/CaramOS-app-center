"""Names typed with the Vietnamese keyboard on (caramos_app_center/typed_keys.py): "zoom" shows as "zôm". What the
keyboard gives is not guessed here: tests/data/lotus-typing.tsv comes from the engine of Lotus itself
(tools/lotus-typing.sh), for every name of the catalog and 200 of the site's list."""

from __future__ import annotations

import json
import unittest
from pathlib import Path
from unittest.mock import patch

from caramos_app_center import apt_apps, typed_keys
from caramos_app_center.apps_api import SiteIndex, catalog_matches
from caramos_app_center.catalog import load_catalog
from caramos_app_center.model import Tab
from caramos_app_center.rowmodel import filter_entries

from test_rowmodel import entry

ROOT = Path(__file__).parents[1]
DATA = ROOT / "usr/share/caramos-app-center"
CATALOG = load_catalog(DATA / "catalog.json", DATA / "recipes")
SITE = json.loads((ROOT / "tests/data/site-names.json").read_text(encoding="utf-8"))
INDEX = SiteIndex.parse(SITE, "vi")
# name -> what Telex and VNI show on CaramOS, and what both show on a keyboard that never gives a word back.
TYPED = {name: shown for name, *shown in (
    line.split("\t") for line in (ROOT / "tests/data/lotus-typing.tsv").read_text(encoding="utf-8").splitlines())}
CATALOG_NAMES = sorted({raw[key] for raw in json.loads((DATA / "catalog.json").read_text(encoding="utf-8"))["apps"]
                        for key in ("name", "name_en") if key in raw})
VIETNAMESE = ("bộ gõ", "chữ ký số", "tiếng Trung", "kế toán", "mô phỏng", "bán hàng", "trò chơi", "văn phòng", "nhạc", "vẽ",
              "học toán", "sửa ảnh", "xem phim", "nhắn tin", "gõ phím", "máy ảo", "bản đồ", "đọc sách", "ghi chú", "mã",
              "số", "cá", "từ điển", "trình duyệt", "tải về", "dọn dẹp", "bảng tính", "cờ", "đồ họa", "lịch", "ổ đĩa", "thư")


def first_three(shown: str) -> set[str]:
    """The names among the first three of each list of the results: the App Center's apps, the site's."""

    ours, site = catalog_matches(CATALOG, shown), []
    for app in INDEX.found(shown)[0]:
        twin = CATALOG.app_for_site(app.flatpak_id, app.slug, app.app_center_id)
        if twin is None:
            site.append(app.name)
        elif twin not in ours:
            ours.append(twin)
    return {app.id for app in ours[:3]} | set(site[:3])


class EveryNameTests(unittest.TestCase):
    def test_the_table_has_every_name(self) -> None:
        names = {name.lower() for name in CATALOG_NAMES} | {app["name"].lower() for app in SITE["apps"]}
        self.assertEqual(set(), names - set(TYPED), "run tools/lotus-typing.sh")
        self.assertEqual("zôm", TYPED["zoom"][0])

    def test_an_app_of_the_catalog_is_among_the_first_three(self) -> None:
        ids = {}
        for app in CATALOG.apps.values():
            ids.setdefault(app.name, app.id)
        for name, app_id in ids.items():
            for shown in dict.fromkeys(TYPED[name.lower()]):
                with self.subTest(name, shown=shown):
                    self.assertIn(app_id, first_three(shown))

    def test_an_app_of_the_site_is_among_the_first_three(self) -> None:
        for app in INDEX.found("")[0]:
            twin = CATALOG.app_for_site(app.flatpak_id, app.slug, app.app_center_id)
            for shown in dict.fromkeys(TYPED[app.name.lower()][:2]):
                with self.subTest(app.name, shown=shown):
                    self.assertIn(twin.id if twin else app.name, first_three(shown))


class SearchTests(unittest.TestCase):
    def test_vietnamese_words_keep_their_results_and_their_order(self) -> None:
        for words in VIETNAMESE:
            with self.subTest(words):
                ours, (site, close) = catalog_matches(CATALOG, words), INDEX.found(words)
                with patch.object(typed_keys, "queries", lambda *_args: []):
                    ours_before, (site_before, close_before) = catalog_matches(CATALOG, words), INDEX.found(words)
                self.assertEqual(ours_before, ours[:len(ours_before)])
                self.assertEqual((site_before[:close_before], close_before), (site[:close], close))
                self.assertLessEqual({app.slug for app in site_before}, {app.slug for app in site})
        for words in ("bộ gõ", "chữ ký số", "tiếng Trung"):
            known = typed_keys.starts(name.lower() for name in CATALOG_NAMES if name.isascii() and name.isalnum())
            self.assertEqual([], typed_keys.queries(words, known))

    def test_the_app_with_that_name_comes_before_those_that_mention_it(self) -> None:
        self.assertEqual("chatgpt", catalog_matches(CATALOG, "ChatGPT")[0].id)

    def test_the_ubuntu_archive(self) -> None:
        apps = [apt_apps.AptApp(name, "", {"C": label}, {"C": "A program"}, {}, {}, "", "", "", "", "", ())
                for name, label in (("moon-lander", "Moon"), ("office-x", "Office X"), ("monhoc", "Môn học"))]
        self.assertEqual(["monhoc", "moon-lander"], [app.package for app in apt_apps.matches(apps, "môn", "vi")])
        self.assertEqual(["office-x"], [app.package for app in apt_apps.matches(apps, "ofice", "vi")])

    def test_the_installed_apps(self) -> None:
        entries = [entry("a", name="Zoom"), entry("b", name="Zotero")]
        found = filter_entries(entries, tab=Tab.YOURS, filter_key="all", query="zôm", autostart_on=set(), running=set(),
                               hidden=set())
        self.assertEqual(["Zoom"], [e.name for e in found])


class KeysTests(unittest.TestCase):
    def test_the_keys_of_a_word(self) -> None:
        known = typed_keys.starts(("zoom", "wps", "text", "facebook", "office", "password", "tasks", "morse", "add", "duo", "uwow",
                                   "k3b", "go2"))
        for shown, keys in (("zôm", ["zoom"]), ("ưps", ["wps"]), ("tẽt", ["text"]), ("facebôk", ["facebook"]),
                            ("ofice", ["office"]), ("pasword", ["password"]), ("taks", ["tasks"]), ("moé", ["morse"]),
                            ("ađ", ["add"]), ("gò", ["go2"]), ("ươ", ["uwo", "uwow"]), ("zoom", []), ("tiếng", []),
                            ("đíco", []), ("ñu", []), ("", [])):
            with self.subTest(shown):
                self.assertEqual(keys, typed_keys.keys(shown, known))

    def test_a_long_word_ends_soon(self) -> None:
        known = typed_keys.starts(("a" * 40, "sasasasasasasasasasa"))
        self.assertEqual([], typed_keys.keys("â" * 30, known))
        self.assertEqual([], typed_keys.keys("ââââáaaaaaaaaaaaaaaaaaaaaaaaaaa", known)[7:])
        self.assertLessEqual(len(typed_keys.queries("sásásásásá " * 20, known)), typed_keys.MAX_QUERIES)


if __name__ == "__main__":
    unittest.main()
