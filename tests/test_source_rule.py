"""The source rule (owner 14/12, sources.py): Ubuntu's archive beats Flathub only when it has the same major.minor
version as Flathub and still ships it; otherwise Flathub, verified first. And the catalog installs every app the way
its page recommends: with the versions of tests/data/source_facts.json (checked by hand, see its "how"), the rule's pick
for every catalog app with several sources is the catalog's own way, unless the catalog says why it keeps its own way
("keep_source"). No GTK."""

from __future__ import annotations

import copy
import json
import unittest
from dataclasses import replace
from pathlib import Path

from caramos_app_center import sources as srcs
from caramos_app_center.catalog import CatalogError, load_catalog, parse_catalog

ROOT = Path(__file__).parents[1]
DATA = ROOT / "usr/share/caramos-app-center"
CATALOG = load_catalog(DATA / "catalog.json", DATA / "recipes")
RAW = json.loads((DATA / "catalog.json").read_text(encoding="utf-8"))
FACTS = json.loads((Path(__file__).parent / "data/source_facts.json").read_text(encoding="utf-8"))["apps"]


def with_versions(app, ubuntu: str | None, flathub: str, verified: bool | None = True) -> list[srcs.Source]:
    """The app's sources with apt's version of its Ubuntu package (None: apt has no such package) and Flathub's."""

    packages = [s.app.targets[0] for s in srcs.sources_of(app) if s.kind == srcs.UBUNTU]
    versions = {package: ubuntu for package in packages} if ubuntu is not None else {}
    return srcs.with_facts(srcs.sources_of(app), apt_versions=versions, flathub_version=flathub,
                           flathub_verified=verified)


def pick(app, ubuntu: str | None, flathub: str, verified: bool | None = True) -> srcs.Source:
    return srcs.rank(with_versions(app, ubuntu, flathub, verified))[0]


def has_both(app) -> bool:
    kinds = {s.kind for s in srcs.sources_of(app)}
    return {srcs.UBUNTU, srcs.FLATHUB} <= kinds


class MajorMinorTests(unittest.TestCase):
    def test_versions(self) -> None:
        cases = (("1.2.2-2ubuntu12", (1, 2)), ("1.4.4", (1, 4)), ("4:23.08.5-0ubuntu4", (23, 8)),
                 ("3.0.20-3build6", (3, 0)), ("1:0.9.28-sdl2-1build2", (0, 9)), ("30.0.2+dfsg-3build1", (30, 0)),
                 ("v2.1", (2, 1)), ("125", (125, None)), ("", None), ("beta", None))
        for version, expected in cases:
            with self.subTest(version):
                self.assertEqual(expected, srcs.major_minor(version))

    def test_same(self) -> None:
        self.assertTrue(srcs.same_major_minor((3, 0), (3, 0)))
        self.assertFalse(srcs.same_major_minor((1, 2), (1, 4)))
        self.assertFalse(srcs.same_major_minor((2, 10), (3, 2)))
        self.assertTrue(srcs.same_major_minor((125, None), (125, 3)))


class RuleTests(unittest.TestCase):
    """The owner's three cases, on catalog apps."""

    def test_inkscape_ubuntu_1_2_against_flathub_1_4_recommends_flathub(self) -> None:
        # The same major version (1) is not enough: 1.2 is not 1.4.
        app = CATALOG.app("inkscape")
        ranked = srcs.rank(with_versions(app, "1.2.2-2ubuntu12", "1.4.4"))
        self.assertEqual([srcs.OWN, srcs.UBUNTU_KEY], [s.key for s in ranked])
        self.assertEqual(srcs.FLATHUB, ranked[0].kind)
        self.assertEqual((False, True), (ranked[1].same, ranked[1].older))

    def test_vlc_ubuntu_3_0_against_flathub_3_0_keeps_ubuntu(self) -> None:
        app = CATALOG.app("vlc")
        self.assertEqual(srcs.OWN, pick(app, "3.0.20-3build6", "3.0.24", verified=False).key)
        self.assertEqual(srcs.OWN, pick(app, "3.0.20-3build6", "3.0.24", verified=True).key)

    def test_vlc_would_go_to_flathub_on_a_new_minor_version(self) -> None:
        self.assertEqual(srcs.FLATHUB_KEY, pick(CATALOG.app("vlc"), "3.0.20-3build6", "3.1.0").key)

    def test_gimp_ubuntu_2_10_against_flathub_3_2_recommends_flathub(self) -> None:
        self.assertEqual(srcs.OWN, pick(CATALOG.app("gimp"), "2.10.36-3ubuntu0.24.04.1", "3.2.8").key)

    def test_ubuntu_with_flathubs_major_minor_beats_a_flathub_app(self) -> None:
        # A GIMP-like app whose Ubuntu package caught up with Flathub: Ubuntu, updated with the system, comes first.
        self.assertEqual(srcs.UBUNTU_KEY, pick(CATALOG.app("gimp"), "3.2.1-1", "3.2.8").key)

    def test_ubuntu_no_longer_shipped_never_beats_flathub(self) -> None:
        self.assertEqual(srcs.FLATHUB_KEY, pick(CATALOG.app("vlc"), None, "3.0.24").key)

    def test_verified_flathub_first_then_unverified_then_older_ubuntu(self) -> None:
        listed = [srcs.Source("u", srcs.UBUNTU, CATALOG.app("vlc"), False, same=False, older=True, maintained=True),
                  srcs.Source("f", srcs.FLATHUB, CATALOG.app("vlc"), False, verified=False),
                  srcs.Source("v", srcs.FLATHUB, CATALOG.app("vlc"), False, verified=True)]
        self.assertEqual(["v", "f", "u"], [s.key for s in srcs.rank(listed)])

    def test_another_version_scheme_is_not_the_same(self) -> None:
        # Klickety: Ubuntu numbers it as KDE Gear (23.08), Flathub as the app (2.1): not the same, and not "older".
        app = replace(CATALOG.app("klickety"), keep_source=None)   # the rule alone, without the school labs' reason
        found = with_versions(app, "4:23.08.5-0ubuntu3", "2.1.26120")
        ubuntu = srcs.by_key(found, srcs.OWN)
        self.assertEqual((srcs.UBUNTU, False, False), (ubuntu.kind, ubuntu.same, ubuntu.older))
        self.assertEqual(srcs.FLATHUB_KEY, srcs.rank(found)[0].key)


class CatalogAgreesWithThePageTests(unittest.TestCase):
    """The first-run picker, a search row's Install and a restored list install the catalog's way
    (sources.recommended without facts); the page recommends by the facts. With today's versions both must agree."""

    def test_every_app_with_ubuntu_and_flathub_has_facts(self) -> None:
        missing = sorted(app.id for app in CATALOG.apps.values() if has_both(app) and app.id not in FACTS)
        self.assertEqual([], missing, "add their versions to tests/data/source_facts.json")
        stale = sorted(app_id for app_id in FACTS if app_id not in CATALOG.apps or not has_both(CATALOG.app(app_id)))
        self.assertEqual([], stale, "tests/data/source_facts.json names apps without both sources")

    def test_the_catalog_way_is_the_rules_pick(self) -> None:
        for app in CATALOG.apps.values():
            if len(srcs.sources_of(app)) < 2:
                continue
            facts = FACTS.get(app.id, {})
            with self.subTest(app.id):
                chosen = pick(app, facts.get("ubuntu"), facts.get("flathub", ""), facts.get("verified"))
                self.assertTrue(chosen.own, f"{app.id}: the page recommends {chosen.key} ({chosen.kind}); install it "
                                            "that way in the catalog, or say why not in keep_source")
                self.assertTrue(srcs.recommended(app).own)

    def test_every_kept_source_is_still_needed(self) -> None:
        # keep_source says why the catalog does not follow the rule: one the rule now agrees with is out of date.
        kept = [app for app in CATALOG.apps.values() if app.keep_source]
        self.assertEqual(["gcompris", "klavaro", "klickety", "kolourpaint", "ktouch", "kturtle", "stellarium", "thonny"],
                         sorted(app.id for app in kept))
        for app in kept:
            facts = FACTS[app.id]
            plain = replace(app, keep_source=None)
            with self.subTest(app.id):
                self.assertFalse(pick(plain, facts["ubuntu"], facts["flathub"], facts["verified"]).own)
                self.assertTrue(app.keep_source["vi"] and app.keep_source["en"])

    def test_school_lab_apps_keep_ubuntu(self) -> None:
        # Owner 14/12: Flathub is a major.minor version ahead for the KDE apps, GCompris, Thonny and Stellarium, but
        # school labs (weak computers, slow networks) keep Ubuntu's light packages; Flathub is the page's second row.
        for app_id in ("gcompris", "kturtle", "thonny", "stellarium", "klickety", "ktouch", "kolourpaint", "klavaro"):
            with self.subTest(app_id):
                app = CATALOG.app(app_id)
                self.assertEqual("apt", app.method)
                self.assertTrue(app.flathub_alias)
                self.assertIn("Phòng máy" if app_id != "klavaro" else "Flathub", app.keep_source["vi"])
                ranked = srcs.rank(with_versions(app, FACTS[app_id]["ubuntu"], FACTS[app_id]["flathub"],
                                                 FACTS[app_id]["verified"]))
                self.assertEqual([srcs.OWN, srcs.FLATHUB_KEY], [s.key for s in ranked])
        for app_id in ("vlc", "tuxpaint", "remmina"):
            with self.subTest(app_id):
                self.assertEqual("apt", CATALOG.app(app_id).method)
                self.assertIsNone(CATALOG.app(app_id).keep_source)
        self.assertEqual(("inkscape",), CATALOG.app("inkscape").ubuntu_packages)


class KeepSourceFieldTests(unittest.TestCase):
    def parsed(self, change):
        data = copy.deepcopy(RAW)
        change({app["id"]: app for app in data["apps"]})
        return parse_catalog(data)

    def test_keep_source_puts_the_catalogs_way_first_whatever_the_facts(self) -> None:
        app = CATALOG.app("klavaro")
        self.assertEqual(srcs.OWN, pick(app, "3.11-1build3", "3.14", verified=True).key)

    def test_bad_keep_source_is_refused(self) -> None:
        cases = {
            "one language": lambda apps: apps["klavaro"].update(keep_source={"vi": "x"}),
            "no other source": lambda apps: apps["telegram"].update(keep_source={"vi": "x", "en": "y"}),
        }
        for name, change in cases.items():
            with self.subTest(name):
                with self.assertRaises(CatalogError):
                    self.parsed(change)


if __name__ == "__main__":
    unittest.main()
