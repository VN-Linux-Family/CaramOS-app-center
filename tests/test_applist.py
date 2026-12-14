import json
import unittest
from datetime import date, datetime, timezone

from caramos_app_center import applist
from caramos_app_center.catalog import App, Catalog
from caramos_app_center.model import Entry, Kind, Origin, Tab


def entry(id, origin, **kw):
    return Entry(id=id, name=id, kind=Kind.APP, tab=Tab.YOURS, section="windows", origin=origin, **kw)


ENTRIES = [
    entry("catalog:zalo-full", Origin.CATALOG, catalog_id="zalo-full", user_installed=True),
    entry("catalog:onlyoffice", Origin.CATALOG, catalog_id="onlyoffice", user_installed=True),
    entry("flatpak:org.kde.krita", Origin.FLATHUB, flatpak_id="org.kde.krita", user_installed=True),
    entry("deb:nginx", Origin.DISTRO, packages=("nginx", "nginx-common"), user_installed=True),
    entry("deb:git", Origin.CARAMOS_REPO, packages=("git", "git:i386"), user_installed=True),
    entry("deb:vim", Origin.DISTRO, packages=("vim",), user_installed=False),
    entry("catalog:copyq", Origin.UPDATE_ADDED, catalog_id="copyq", user_installed=True),
    entry("deb:firefox", Origin.PREINSTALLED, packages=("firefox",), user_installed=False),
    entry("deb:mystery", Origin.UNKNOWN, packages=("mystery",), user_installed=True),
]
NOW = datetime(2026, 12, 5, 9, 30, tzinfo=timezone.utc)


def export():
    return applist.export_list(ENTRIES, caramos="1.5.4.4", edition="xfce", now=NOW, automatic={"nginx-common"})


def doc(**over):
    base = {"format": "caramos-apps", "version": 1, "exported": "2026-12-05T09:30:00+00:00", "caramos": "1.5.4.4",
            "edition": "xfce", "catalog": [], "flathub": [], "apt": []}
    base.update(over)
    return json.dumps(base)


class ExportTest(unittest.TestCase):
    def test_export_contents_and_exact_keys(self):
        data = export()
        self.assertEqual(set(data), {"format", "version", "exported", "caramos", "edition", "catalog", "flathub", "apt"})
        self.assertEqual(data["catalog"], ["onlyoffice", "zalo-full"])
        self.assertEqual(data["flathub"], ["org.kde.krita"])
        self.assertEqual(data["apt"], ["git", "nginx"])
        self.assertNotIn("copyq", data["catalog"])
        self.assertNotIn("firefox", data["apt"])

    def test_export_rules_of_what_is_listed(self):
        from dataclasses import replace
        runtime = replace(entry("flatpak:org.freedesktop.Platform", Origin.FLATHUB,
                                flatpak_id="org.freedesktop.Platform", user_installed=True),
                          tab=Tab.SYSTEM, kind=Kind.LIBRARY)
        library = replace(entry("deb:libfoo", Origin.DISTRO, packages=("libfoo1",), user_installed=True),
                          tab=Tab.SYSTEM, kind=Kind.LIBRARY)
        added = entry("deb:added", Origin.UPDATE_ADDED, packages=("added-pkg",), user_installed=True)
        other = entry("deb:other", Origin.OTHER_REPO, packages=("other-pkg",), user_installed=True)
        other_with_app = entry("catalog:onlyoffice", Origin.CATALOG, catalog_id="onlyoffice", packages=("onlyoffice-x",),
                               user_installed=True)
        data = applist.export_list([runtime, library, added, other, other_with_app], caramos="1", edition="",
                                   now=NOW, automatic=set())
        self.assertEqual(data["flathub"], [])                # a runtime comes with its apps
        self.assertEqual(data["apt"], ["libfoo1"])           # a library the person installed, System tab or not
        self.assertEqual(data["catalog"], ["onlyoffice"])    # another archive only with a catalog app
        self.assertNotIn("added-pkg", data["apt"])
        self.assertNotIn("other-pkg", data["apt"])

    def test_export_skips_unknown_origin(self):
        self.assertNotIn("mystery", export()["apt"])

    def test_export_round_trips_through_parse(self):
        parsed = applist.parse_list(json.dumps(export()))
        self.assertEqual((parsed.catalog, parsed.flathub, parsed.apt), (["onlyoffice", "zalo-full"],
                         ["org.kde.krita"], ["git", "nginx"]))
        self.assertEqual((parsed.caramos, parsed.edition), ("1.5.4.4", "xfce"))

    def test_file_name(self):
        self.assertEqual(applist.file_name(date(2026, 12, 5), "sao-luu-ung-dung"), "sao-luu-ung-dung-2026-12-05.caramos-apps")
        self.assertEqual(applist.file_name(date(2026, 12, 5), "app-backup"), "app-backup-2026-12-05.caramos-apps")


class SystemTest(unittest.TestCase):
    def test_caramos_version_takes_upstream_part(self):
        seen = []

        def run(args):
            seen.append(args)
            return "1.5.4.4-0caramos2"
        self.assertEqual(applist.caramos_version(run), "1.5.4.4")
        self.assertEqual(seen, [["dpkg-query", "-W", "-f=${Version}", "caramos-ota"]])
        self.assertEqual(applist.caramos_version(lambda args: ""), "")
        self.assertEqual(applist.caramos_version(lambda args: "1.5"), "1.5")

    def test_edition(self):
        self.assertEqual(applist.edition({"XDG_CURRENT_DESKTOP": "X-Cinnamon"}), "cinnamon")
        self.assertEqual(applist.edition({"XDG_CURRENT_DESKTOP": "XFCE"}), "xfce")
        self.assertEqual(applist.edition({"XDG_CURRENT_DESKTOP": "GNOME"}), "")
        self.assertEqual(applist.edition({}), "")


class ParseTest(unittest.TestCase):
    def test_parse_rejects(self):
        bad = ["{not json", doc(format="other"), doc(version=2), doc(apt="git"), doc(apt=["-rf"]),
               doc(catalog=["../x"]), doc(apt=["a/b"]), doc(flathub=["notflathub"]), doc(apt=["git:i386"]),
               doc(catalog=[1]), doc(extra=1), "[]", "x" * (1024 * 1024 + 1),
               doc(catalog=[f"app{i}" for i in range(201)]),
               doc(catalog=[f"a{i}" for i in range(100)], apt=[f"pkg{i}" for i in range(101)]),
               json.dumps({"format": "caramos-apps", "version": 1})]
        for text in bad:
            with self.subTest(text=text[:40]):
                with self.assertRaises(applist.AppListError):
                    applist.parse_list(text)

    def test_parse_deeply_nested_json(self):
        for text in ("[" * 100000, "[" * 500000):
            with self.assertRaises(applist.AppListError):
                applist.parse_list(text)

    def test_parse_accepts_max_items(self):
        parsed = applist.parse_list(doc(catalog=[f"app{i}" for i in range(200)]))
        self.assertEqual(len(parsed.catalog), 200)


def _catalog_app(app_id: str) -> App:
    return App(id=app_id, name=app_id, category="", method="recipe", targets=(app_id,), summary={"vi": "", "en": ""},
               pros={"vi": [], "en": []}, cons={"vi": [], "en": []}, size_mb=1, detect={"deb": app_id},
               recipe_source="vendor-deb")


CATALOG = Catalog(apps={app_id: _catalog_app(app_id) for app_id in ("zalo-full", "onlyoffice", "gimp")}, steps=(),
                  categories=())


def app_list(**kw):
    base = dict(caramos="1", edition="", exported="", catalog=[], flathub=[], apt=[])
    base.update(kw)
    return applist.AppList(**base)


class PlanTest(unittest.TestCase):
    def test_plan_present_and_to_install(self):
        plan = applist.plan_import(
            app_list(catalog=["zalo-full", "gimp"], flathub=["org.kde.krita", "org.gimp.GIMP"], apt=["nginx", "htop"]),
            ENTRIES, CATALOG, simulate=lambda packages: {})
        self.assertEqual(plan.catalog, ["gimp"])
        self.assertEqual(plan.flathub, ["org.gimp.GIMP"])
        self.assertEqual(plan.apt, ["htop"])
        self.assertEqual(sorted(plan.present), ["nginx", "org.kde.krita", "zalo-full"])
        self.assertEqual(plan.impossible, [])

    def test_plan_reasons(self):
        asked = []

        def simulate(packages):
            asked.append(packages)
            return {"foo": "not-in-archive", "bar": "would-remove"}
        plan = applist.plan_import(app_list(catalog=["nope"], apt=["foo", "bar", "baz"]), ENTRIES, CATALOG,
                                   simulate=simulate)
        self.assertEqual(asked, [["foo", "bar", "baz"]])
        self.assertEqual(plan.apt, ["baz"])
        self.assertEqual(plan.catalog, [])
        self.assertEqual(sorted(plan.impossible),
                         [("bar", "would-remove"), ("foo", "not-in-archive"), ("nope", "unknown-app")])

    def test_plan_skips_simulation_when_nothing_to_install(self):
        def simulate(packages):
            raise AssertionError("not called")
        applist.plan_import(app_list(apt=["nginx"]), ENTRIES, CATALOG, simulate=simulate)

    def test_import_step_is_one_batch(self):
        plan = applist.ImportPlan(catalog=["gimp"], flathub=["org.gimp.GIMP"], apt=["htop", "jq"], present=[],
                                  impossible=[])
        self.assertEqual(applist.import_step(plan), ("batch", ["install=gimp", "flathub-install=org.gimp.GIMP",
                                                               "pkg-install=htop", "pkg-install=jq"]))


class SimulateTest(unittest.TestCase):
    def fake(self, outputs):
        calls = []

        def run(args):
            calls.append(args)
            return outputs(args[args.index("--") + 1:])
        return run, calls

    def test_clean_combined_run_is_one_call(self):
        run, calls = self.fake(lambda pk: "Inst htop\n")
        self.assertEqual(applist.simulate_install(["htop", "jq"], run), {})
        self.assertEqual(calls, [["apt-get", "-s", "install", "--no-remove", "--", "htop", "jq"]])

    def test_empty_input_runs_nothing(self):
        run, calls = self.fake(lambda pk: "")
        self.assertEqual(applist.simulate_install([], run), {})
        self.assertEqual(calls, [])

    def test_reasons_per_package(self):
        def outputs(pk):
            if pk == ["a", "b", "c", "d"]:
                return "E: failed"
            return {"a": "E: Unable to locate package a\n",
                    "b": "E: Packages need to be removed but remove is disabled.\n",
                    "c": "Package 'c' has no installation candidate\n",
                    "d": "Inst d\n"}[pk[0]] if pk[0] != "e" else ""
        run, _ = self.fake(outputs)
        self.assertEqual(applist.simulate_install(["a", "b", "c", "d"], run),
                         {"a": "not-in-archive", "b": "would-remove", "c": "not-in-archive"})

    def test_other_failure_and_empty_output(self):
        def outputs(pk):
            if len(pk) > 1:
                return "E: boom"
            return "E: Unmet dependencies" if pk == ["x"] else ""
        run, _ = self.fake(outputs)
        self.assertEqual(applist.simulate_install(["x", "y"], run),
                         {"x": "simulation-failed", "y": "simulation-failed"})

    def test_combined_failure_with_clean_individual_runs_fails_all(self):
        run, _ = self.fake(lambda pk: "E: Conflict" if len(pk) > 1 else "Inst x\n")
        self.assertEqual(applist.simulate_install(["x", "y"], run),
                         {"x": "simulation-failed", "y": "simulation-failed"})

    def test_runner_failing_on_combined_run(self):
        run, _ = self.fake(lambda pk: "")
        self.assertEqual(applist.simulate_install(["x"], run), {"x": "simulation-failed"})


if __name__ == "__main__":
    unittest.main()
