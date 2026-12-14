"""The sources of one app and which one to recommend (sources.py), the catalog's "ubuntu" field, Flathub's version, and
backups that keep the source (applist.py). No GTK. Tests run without a .mo file, so they assert the English msgids."""

from __future__ import annotations

import copy
import json
import os
import unittest
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

from caramos_app_center import applist, applist_flow
from caramos_app_center import sources as srcs
from caramos_app_center.catalog import CatalogError, apt_app, flathub_app, load_catalog, parse_catalog
from caramos_app_center.flathub import fetch_app
from caramos_app_center.model import Entry, Kind, Origin, Tab

ROOT = Path(__file__).parents[1]
DATA = ROOT / "usr/share/caramos-app-center"
CATALOG = load_catalog(DATA / "catalog.json", DATA / "recipes")
RAW = json.loads((DATA / "catalog.json").read_text(encoding="utf-8"))


def english():
    return patch.dict(os.environ, {"LANGUAGE": "en_US:en", "LANG": "en_US.UTF-8", "LC_ALL": "", "LC_MESSAGES": ""})


def source(kind: str, *, own: bool = False, key: str = "", **facts) -> srcs.Source:
    app = flathub_app("org.example.App", name="App", summary="", size_mb=1)
    return srcs.Source(key or kind, kind, app, own, **facts)


class SourcesOfTests(unittest.TestCase):
    def test_a_developers_app_with_a_flathub_copy_has_two_sources(self) -> None:
        found = srcs.sources_of(CATALOG.app("vscode"))
        self.assertEqual([(srcs.OWN, srcs.VENDOR), (srcs.FLATHUB_KEY, srcs.FLATHUB)], [(s.key, s.kind) for s in found])
        self.assertEqual("com.visualstudio.code", found[1].app.flatpak_id)
        self.assertEqual("Visual Studio Code", found[1].app.name)   # the catalog's name, not the Flathub id

    def test_an_ubuntu_app_with_a_flathub_copy(self) -> None:
        found = srcs.sources_of(CATALOG.app("vlc"))
        self.assertEqual([srcs.UBUNTU, srcs.FLATHUB], [s.kind for s in found])
        self.assertTrue(found[0].own)

    def test_a_flathub_app_with_ubuntus_package(self) -> None:
        found = srcs.sources_of(CATALOG.app("gimp"))
        self.assertEqual([(srcs.OWN, srcs.FLATHUB), (srcs.UBUNTU_KEY, srcs.UBUNTU)], [(s.key, s.kind) for s in found])
        twin = found[1].app
        self.assertEqual(("apt", ("gimp",)), (twin.method, twin.targets))
        self.assertEqual(CATALOG.app("gimp").icon, twin.icon)

    def test_one_source_for_apps_without_another(self) -> None:
        for app_id in ("firefox", "telegram", "zalo-full"):
            with self.subTest(app_id):
                self.assertEqual([srcs.OWN], [s.key for s in srcs.sources_of(CATALOG.app(app_id))])

    def test_notions_own_flatpak_has_the_flathub_id_so_flathub_is_not_another_source(self) -> None:
        # The developer's repository installs com.notion.app.desktop.notion too: once installed the two are one id.
        app = CATALOG.app("notion")
        self.assertEqual(app.flathub_alias, (app.detect or {}).get("flatpak"))
        self.assertEqual(1, len(srcs.sources_of(app)))

    def test_twin_ids_name_every_source(self) -> None:
        self.assertEqual(("google-chrome", "com.google.Chrome"), srcs.twin_ids(CATALOG.app("google-chrome")))
        self.assertEqual(("gimp", "gimp"), srcs.twin_ids(CATALOG.app("gimp")))

    def test_app_of_source(self) -> None:
        chrome, gimp, vlc = CATALOG.app("google-chrome"), CATALOG.app("gimp"), CATALOG.app("vlc")
        self.assertEqual((chrome, srcs.FLATHUB_KEY), srcs.app_of_source(CATALOG, flatpak_id="com.google.Chrome"))
        self.assertEqual((gimp, srcs.OWN), srcs.app_of_source(CATALOG, flatpak_id="org.gimp.GIMP"))
        self.assertEqual((gimp, srcs.UBUNTU_KEY), srcs.app_of_source(CATALOG, package="gimp"))
        self.assertEqual((vlc, srcs.OWN), srcs.app_of_source(CATALOG, package="vlc"))
        self.assertIsNone(srcs.app_of_source(CATALOG, flatpak_id="org.example.Nothing"))
        self.assertIsNone(srcs.app_of_source(CATALOG, package="nginx"))


class RankTests(unittest.TestCase):
    def test_the_owners_order(self) -> None:
        # Owner 14/12: the developer's > Ubuntu's when the same major.minor version and shipped > Flathub verified >
        # Flathub > community; an older Ubuntu version after Flathub.
        listed = [
            source(srcs.COMMUNITY, key="community"),
            source(srcs.UBUNTU, key="ubuntu-older", same=False, older=True, maintained=True),
            source(srcs.FLATHUB, key="flathub", verified=False),
            source(srcs.FLATHUB, key="flathub-verified", verified=True),
            source(srcs.UBUNTU, key="ubuntu-same", same=True, older=False, maintained=True),
            source(srcs.VENDOR, key="vendor"),
        ]
        self.assertEqual(["vendor", "ubuntu-same", "flathub-verified", "flathub", "ubuntu-older", "community"],
                         [s.key for s in srcs.rank(listed)])

    def test_ubuntu_no_longer_shipped_goes_after_flathub(self) -> None:
        listed = [source(srcs.UBUNTU, key="u", same=True, older=False, maintained=False), source(srcs.FLATHUB, key="f")]
        self.assertEqual(["f", "u"], [s.key for s in srcs.rank(listed)])

    def test_flathub_beats_a_community_build(self) -> None:
        listed = [source(srcs.COMMUNITY, own=True, key="c"), source(srcs.FLATHUB, key="f")]
        self.assertEqual(["f", "c"], [s.key for s in srcs.rank(listed)])

    def test_unknown_facts_keep_the_catalogs_own_way_first(self) -> None:
        # Before Flathub answers: the catalog's Flathub app before Ubuntu's twin, and the catalog's Ubuntu app before
        # Flathub's twin.
        self.assertEqual([srcs.OWN, srcs.UBUNTU_KEY], [s.key for s in srcs.rank(srcs.sources_of(CATALOG.app("gimp")))])
        self.assertEqual([srcs.OWN, srcs.FLATHUB_KEY], [s.key for s in srcs.rank(srcs.sources_of(CATALOG.app("vlc")))])

    def test_without_facts_every_catalog_app_is_recommended_its_own_way(self) -> None:
        # The picker, a tile's Install and a restored list install the catalog's way: the same as the page's first row.
        for app in CATALOG.apps.values():
            with self.subTest(app.id):
                self.assertTrue(srcs.recommended(app).own)

    def test_equal_sources_keep_the_catalogs_order(self) -> None:
        listed = [source(srcs.FLATHUB, key="a"), source(srcs.FLATHUB, key="b", own=True), source(srcs.FLATHUB, key="c")]
        self.assertEqual(["b", "a", "c"], [s.key for s in srcs.rank(listed)])


class FactsTests(unittest.TestCase):
    def test_major(self) -> None:
        for version, major in (("4:23.08.5-0ubuntu4", 23), ("3.0.20-3build6", 3), ("v1.4.2", 1), ("25.08.3", 25),
                               ("2:1snap1-0ubuntu3", 1), ("", None), ("beta", None)):
            with self.subTest(version):
                self.assertEqual(major, srcs.major(version))

    def test_short_version(self) -> None:
        self.assertEqual("23.08.5", srcs.short_version("4:23.08.5-0ubuntu4"))
        self.assertEqual("30.0.2", srcs.short_version("30.0.2+dfsg-3build1"))
        self.assertEqual("3.0.24", srcs.short_version("3.0.24"))

    def test_ubuntus_older_major_version_puts_flathub_first(self) -> None:
        # VLC if Flathub had a 4.0: Ubuntu 24.04 has 3.0.
        found = srcs.with_facts(srcs.sources_of(CATALOG.app("vlc")), apt_versions={"vlc": "3.0.20-3build6"},
                                flathub_version="4.0.1", flathub_verified=True, flathub_size=60_000_000)
        ranked = srcs.rank(found)
        self.assertEqual([srcs.FLATHUB_KEY, srcs.OWN], [s.key for s in ranked])
        self.assertEqual((True, "4.0.1", 60), (ranked[0].verified, ranked[0].version, ranked[0].size_mb))
        self.assertEqual((True, True, "3.0.20-3build6"), (ranked[1].older, ranked[1].maintained, ranked[1].version))

    def test_the_same_major_version_keeps_ubuntu_first(self) -> None:
        found = srcs.with_facts(srcs.sources_of(CATALOG.app("vlc")), apt_versions={"vlc": "3.0.20-3build6"},
                                flathub_version="3.0.24", flathub_verified=True)
        self.assertEqual([srcs.OWN, srcs.FLATHUB_KEY], [s.key for s in srcs.rank(found)])

    def test_a_package_apt_does_not_have_is_not_shipped(self) -> None:
        found = srcs.with_facts(srcs.sources_of(CATALOG.app("vlc")), apt_versions={}, flathub_version="3.0.24")
        self.assertEqual(False, found[0].maintained)
        self.assertEqual([srcs.FLATHUB_KEY, srcs.OWN], [s.key for s in srcs.rank(found)])

    def test_ubuntus_twin_of_a_newer_flathub_app(self) -> None:
        found = srcs.with_facts(srcs.sources_of(CATALOG.app("gimp")), apt_versions={"gimp": "2.10.36-3ubuntu0.24.04.1"},
                                flathub_version="3.0.6", flathub_verified=True)
        ranked = srcs.rank(found)
        self.assertEqual([srcs.OWN, srcs.UBUNTU_KEY], [s.key for s in ranked])
        self.assertTrue(ranked[1].older)

    def test_without_versions_the_facts_stay_unknown(self) -> None:
        found = srcs.with_facts(srcs.sources_of(CATALOG.app("gimp")), apt_versions=None, flathub_version="")
        self.assertEqual([None, None], [s.older for s in found])

    def test_installed_sources(self) -> None:
        chrome = srcs.sources_of(CATALOG.app("google-chrome"))
        self.assertEqual([srcs.FLATHUB_KEY], [s.key for s in srcs.installed_sources(
            chrome, installed_ids=set(), flatpaks={"com.google.Chrome"}, debs=set())])
        self.assertEqual([srcs.OWN, srcs.FLATHUB_KEY], [s.key for s in srcs.installed_sources(
            chrome, installed_ids={"google-chrome"}, flatpaks={"com.google.Chrome"}, debs=set())])
        gimp = srcs.sources_of(CATALOG.app("gimp"))
        self.assertEqual([srcs.UBUNTU_KEY], [s.key for s in srcs.installed_sources(
            gimp, installed_ids=set(), flatpaks=set(), debs={"gimp"})])


class TextTests(unittest.TestCase):
    def test_reasons(self) -> None:
        with english():
            cases = [
                (source(srcs.VENDOR), "The developer's own version, updates itself"),
                (source(srcs.UBUNTU, older=False, maintained=True), "Ubuntu software archive, updated with the system"),
                (source(srcs.UBUNTU, older=True), "Ubuntu software archive, an older version"),
                (source(srcs.FLATHUB, verified=True), "Flathub, verified by the developer, runs apart from the system"),
                (source(srcs.FLATHUB, verified=False),
                 "Flathub, runs apart from the system, not made by the developer"),
                (source(srcs.FLATHUB), "Flathub, runs apart from the system"),
                (source(srcs.COMMUNITY), "Community build, not the developer's"),
            ]
            for item, text in cases:
                with self.subTest(text):
                    self.assertEqual(text, srcs.reason(item))

    def test_sentence(self) -> None:
        with english():
            self.assertEqual("Flathub, runs apart from the system. Version 3.0.24, about 90 MB.",
                             srcs.sentence(source(srcs.FLATHUB, version="3.0.24", size_mb=90)))
            self.assertEqual("Flathub, runs apart from the system. Version 3.0.24.",
                             srcs.sentence(source(srcs.FLATHUB, version="3.0.24")))
            self.assertEqual("The developer's own version, updates itself. About 1.3 GB.",
                             srcs.sentence(source(srcs.VENDOR, size_mb=1300)))

    def test_count_hint(self) -> None:
        with english():
            self.assertEqual("", srcs.count_hint(1))
            self.assertEqual("2 sources", srcs.count_hint(2))


class CatalogFieldTests(unittest.TestCase):
    def parsed(self, change) -> None:
        data = copy.deepcopy(RAW)
        change({app["id"]: app for app in data["apps"]})
        return parse_catalog(data)

    def test_ubuntu_packages_load(self) -> None:
        self.assertEqual(("gimp",), CATALOG.app("gimp").ubuntu_packages)
        self.assertEqual((), CATALOG.app("vlc").ubuntu_packages)

    def test_bad_ubuntu_fields_are_refused(self) -> None:
        cases = {
            "not a list": lambda apps: apps["gimp"].update(ubuntu="gimp"),
            "bad name": lambda apps: apps["gimp"].update(ubuntu=["GIMP!"]),
            "an apt app": lambda apps: apps["vlc"].update(ubuntu=["vlc"]),
            "also hidden": lambda apps: apps["onedrive"].update(ubuntu=["onedrive"]),
            "two apps": lambda apps: apps["inkscape"].update(ubuntu=["gimp"]),
        }
        for name, change in cases.items():
            with self.subTest(name):
                with self.assertRaises(CatalogError):
                    self.parsed(change)

    def test_ubuntu_twins_are_not_offered_again_by_search(self) -> None:
        # ui/search.py leaves every catalog app's Ubuntu packages out of the archive's results; the test reads the
        # same list the view builds.
        skipped = {p for app in CATALOG.apps.values() for p in app.ubuntu_packages}
        self.assertTrue({"gimp", "obs-studio", "kdenlive"} <= skipped)


class FlathubVersionTests(unittest.TestCase):
    def test_the_newest_release(self) -> None:
        answers = {
            "https://flathub.org/api/v2/appstream/org.videolan.VLC": {
                "id": "org.videolan.VLC", "type": "desktop-application", "name": "VLC",
                "releases": [{"version": "3.0.24"}, {"version": "3.0.23"}]},
            "https://flathub.org/api/v2/summary/org.videolan.VLC": {"installed_size": 90_000_000},
            "https://flathub.org/api/v2/verification/org.videolan.VLC/status": {"verified": True},
        }
        app = fetch_app("org.videolan.VLC", get_json=answers.__getitem__)
        self.assertEqual(("3.0.24", True), (app.version, app.verified))

    def test_no_releases(self) -> None:
        answers = {
            "https://flathub.org/api/v2/appstream/org.example.App": {"id": "org.example.App", "type": "desktop"},
            "https://flathub.org/api/v2/summary/org.example.App": {},
            "https://flathub.org/api/v2/verification/org.example.App/status": {},
        }
        self.assertEqual("", fetch_app("org.example.App", get_json=answers.__getitem__).version)


def entry(key: str, name: str, origin: Origin, **kwargs) -> Entry:
    values = dict(id=key, name=name, kind=Kind.APP, origin=origin, tab=Tab.YOURS, section="windows", packages=(),
                  user_installed=True)
    values.update(kwargs)
    return Entry(**values)


def app_list(**kw) -> applist.AppList:
    base = dict(caramos="1.5.4.9", edition="cinnamon", exported="", catalog=[], flathub=[], apt=[])
    base.update(kw)
    return applist.AppList(**base)


def no_simulation(packages: list[str]) -> dict[str, str]:
    return {}


class BackupTests(unittest.TestCase):
    CHROME_FLATPAK = entry("flatpak:com.google.Chrome", "Google Chrome", Origin.FLATHUB, flatpak_id="com.google.Chrome")
    CHROME_DEB = entry("catalog:google-chrome", "Google Chrome", Origin.CATALOG, catalog_id="google-chrome",
                       packages=("google-chrome-stable",))
    GIMP_DEB = entry("deb:gimp", "GIMP", Origin.DISTRO, packages=("gimp",))

    def test_the_list_keeps_the_source_each_app_came_from(self) -> None:
        found = sorted(applist._exported([self.CHROME_FLATPAK, self.GIMP_DEB,
                                          entry("catalog:vscode", "VS Code", Origin.CATALOG, catalog_id="vscode")],
                                         set()))
        self.assertEqual([("apt", frozenset({"gimp"})), ("catalog", frozenset({"vscode"})),
                          ("flathub", frozenset({"com.google.Chrome"}))], found)

    def test_restore_installs_each_from_its_source(self) -> None:
        plan = applist.plan_import(app_list(catalog=["vscode"], flathub=["com.google.Chrome"], apt=["gimp"]), [],
                                   CATALOG, simulate=no_simulation)
        self.assertEqual((["vscode"], ["com.google.Chrome"], ["gimp"]), (plan.catalog, plan.flathub, plan.apt))
        self.assertEqual(("batch", ["install=vscode", "flathub-install=com.google.Chrome", "pkg-install=gimp"]),
                         applist.import_step(plan))

    def test_an_older_list_installs_the_recommended_source(self) -> None:
        # A list written before 1.4.2 names catalog apps only by id: they come from the source the page recommends.
        plan = applist.plan_import(app_list(catalog=["google-chrome", "gimp", "vlc"]), [], CATALOG,
                                   simulate=no_simulation)
        self.assertEqual((["google-chrome", "gimp", "vlc"], [], []), (plan.catalog, plan.flathub, plan.apt))

    def test_a_recommended_flathub_source_goes_to_flathub(self) -> None:
        def flathub_first(app):
            found = srcs.sources_of(app)
            return next((s for s in found if s.key == srcs.FLATHUB_KEY), found[0])

        with patch.object(srcs, "recommended", flathub_first):
            plan = applist.plan_import(app_list(catalog=["google-chrome", "gimp"]), [], CATALOG, simulate=no_simulation)
        self.assertEqual((["gimp"], ["com.google.Chrome"]), (plan.catalog, plan.flathub))

    def test_an_app_here_from_another_source_is_not_installed_again(self) -> None:
        plan = applist.plan_import(app_list(catalog=["google-chrome"], flathub=["org.gimp.GIMP"]),
                                   [self.CHROME_FLATPAK, self.GIMP_DEB], CATALOG, simulate=no_simulation)
        self.assertEqual(([], []), (plan.catalog, plan.flathub))
        self.assertEqual(["google-chrome", "org.gimp.GIMP"], plan.present)

    def test_a_flathub_twin_counts_as_here_when_the_app_is_installed_its_own_way(self) -> None:
        plan = applist.plan_import(app_list(flathub=["com.google.Chrome"], apt=["obs-studio"]), [self.CHROME_DEB],
                                   CATALOG, simulate=no_simulation)
        self.assertEqual((["com.google.Chrome"], [], ["obs-studio"]), (plan.present, plan.flathub, plan.apt))
        self.assertEqual({"com.google.Chrome": "Google Chrome"},
                         applist_flow.present_names(plan, [self.CHROME_DEB], CATALOG))

    def test_present_names_use_the_catalog_name_for_another_source(self) -> None:
        plan = applist.ImportPlan(catalog=[], flathub=[], apt=[], present=["org.videolan.VLC"], impossible=[])
        self.assertEqual({"org.videolan.VLC": "VLC"}, applist_flow.present_names(plan, [], CATALOG))


if __name__ == "__main__":
    unittest.main()
