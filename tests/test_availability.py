"""An app whose packages this computer's software sources do not have is known before the password (availability.py): its
page, its tile and the picker have no Install for it and say why."""

from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest.mock import patch

import test_search_view as base
from caramos_app_center import availability, sources, ubuntu
from caramos_app_center.availability import ARCHIVE, CARAMOS, RELEASE
from caramos_app_center.catalog import CatalogError, parse_catalog

CATALOG = base.CATALOG
SPECS = base.DATA / "recipes/specs"
KY_SO, GIMP = CATALOG.app("caramos-ky-so"), CATALOG.app("gimp")


def fake_apt(packages: dict[str, list[tuple[str, bool]]], *, candidates: set[str] | None = None,
             release: str = "resolute", provided: tuple[str, ...] = (), caramos: str = "resolute"):
    """apt_pkg with these packages: name -> versions (the version, whether a source has it). candidates: the ones apt
    would install, all of them by default. caramos: the release of the CaramOS archive's list, "" without one."""

    def version(text: str, in_source: bool):
        return types.SimpleNamespace(ver_str=text, file_list=[(types.SimpleNamespace(not_source=not in_source), 0)])

    cache_packages = {name: types.SimpleNamespace(name=name, version_list=[version(*v) for v in versions],
                                                  provides_list=["x"] if name in provided else [])
                      for name, versions in packages.items()}

    class Cache(dict):
        file_list = [types.SimpleNamespace(origin="Ubuntu", archive=release, component="universe")] + [
            types.SimpleNamespace(origin="LP-PPA-vietnamlinuxfamily-caram-os", archive=name, component="main")
            for name in (caramos,) if name]

    class DepCache:
        def __init__(self, _cache) -> None:
            pass

        def get_candidate_ver(self, package):
            return package.version_list[-1] if package.version_list and (
                candidates is None or package.name in candidates) else None

    def compare(one: str, other: str) -> int:
        a, b = ([int(n) for n in text.split("+")[0].split(".")] for text in (one, other))
        return (a > b) - (a < b)

    return types.SimpleNamespace(init=lambda: None, Cache=lambda _progress: Cache(cache_packages), DepCache=DepCache,
                                 version_compare=compare)


class AptTests(unittest.TestCase):
    def missing(self, apt, needs, *, ours=(), age: float | None = 1.0, codename: str = "resolute"):
        with patch.dict(sys.modules, {"apt_pkg": apt}), patch.object(ubuntu, "codename", lambda: codename), \
                patch.object(availability, "apt_lists_age_hours", lambda: age):
            return availability.missing_packages(needs, ours)

    def test_a_package_without_a_candidate_is_missing(self) -> None:
        # Epoptes on Ubuntu 26.04: apt still knows the name, but nothing can be installed.
        apt = fake_apt({"vlc": [("3.0", True)], "epoptes": []})
        self.assertEqual({"epoptes", "caramos-ky-so"}, self.missing(apt, ["vlc", "epoptes", "caramos-ky-so"]))

    def test_a_name_that_another_package_provides_is_there(self) -> None:
        self.assertEqual(set(), self.missing(fake_apt({"mail": []}, provided=("mail",)), ["mail"]))

    def test_a_version_counts_whatever_a_pin_says(self) -> None:
        need = ["veyon-service>=4.11"]
        self.assertEqual(set(need), self.missing(fake_apt({"veyon-service": [("4.9.7", True)]}), need))
        # Veyon 4.7 is pinned, 4.11 is in the CaramOS archive: installing 4.11 lifts the pin.
        both = fake_apt({"veyon-service": [("4.11.7", True), ("4.7.5+repack1", True)]}, candidates=set())
        self.assertEqual(set(), self.missing(both, need))
        # A version that only the installed package has cannot be downloaded.
        self.assertEqual(set(need), self.missing(fake_apt({"veyon-service": [("4.11.7", False)]}), need))

    def test_nothing_is_said_when_the_lists_cannot_tell(self) -> None:
        empty = fake_apt({})
        self.assertIsNone(self.missing(empty, ["vlc"], age=None))
        self.assertIsNone(self.missing(empty, ["vlc"], age=8 * 24.0))
        self.assertIsNone(self.missing(empty, ["vlc"], codename="noble"))   # lists of another release only
        broken = types.SimpleNamespace(init=lambda: (_ for _ in ()).throw(SystemError("no cache")))
        self.assertIsNone(self.missing(broken, ["vlc"]))


    def test_an_app_of_caramos_is_not_missing_without_the_list_of_its_archive(self) -> None:
        """Launchpad did not answer, or apt reads its lists right now and Ubuntu's came first: the helper reads them
        again before it installs, so the button stays."""

        needs, ours = ["caramos-ky-so", "epoptes"], {"caramos-ky-so"}
        for archive in ("", "noble"):
            with self.subTest(archive):
                self.assertEqual({"epoptes"}, self.missing(fake_apt({}, caramos=archive), needs, ours=ours))
        self.assertEqual(set(needs), self.missing(fake_apt({}), needs, ours=ours))


class CatalogTests(unittest.TestCase):
    def test_each_source_with_its_reason(self) -> None:
        gone = {"caramos-ky-so", "vlc", "gimp", "veyon-service>=4.11", "ttf-mscorefonts-installer"}
        asked: list[str] = []

        def missing(needs, ours):
            asked.extend(needs)
            self.assertEqual({"caramos-ky-so", "caramos-business", "veyon-service>=4.11"}, set(ours))
            return gone

        with patch.object(ubuntu, "codename", lambda: "resolute"):
            found = availability.unavailable(CATALOG, SPECS, missing)
        self.assertEqual({("caramos-ky-so", sources.OWN): CARAMOS, ("veyon-4-11", sources.OWN): CARAMOS,
                          ("vlc", sources.OWN): ARCHIVE, ("ms-fonts", sources.OWN): ARCHIVE,
                          ("gimp", sources.UBUNTU_KEY): ARCHIVE}, found)
        self.assertLessEqual(gone | {"remmina", "caramos-business"}, set(asked))

    def test_an_address_for_another_release_only(self) -> None:
        with patch.object(ubuntu, "codename", lambda: "plucky"):
            found = availability.unavailable(CATALOG, SPECS, lambda _needs, _ours: None)
        self.assertEqual({(name, sources.OWN): RELEASE for name in ("pgadmin4", "mega", "onedrive", "docker", "dropbox", "tailscale")},
                         found)

    def test_only_a_newer_release_is_asked_about(self) -> None:
        """The catalog is made for noble, where every app of it installs: a package that apt does not name there means
        lists that are missing or old. Nor is anything said on a computer that does not name its release."""

        for codename, asked in (("noble", False), ("", False), ("resolute", True), ("plucky", True)):
            with self.subTest(codename), patch.object(ubuntu, "codename", lambda name=codename: name):
                self.assertEqual(asked, availability.can_lack_apps())

    def test_needs_apt_is_checked(self) -> None:
        data = json.loads((base.DATA / "catalog.json").read_text(encoding="utf-8"))
        fonts = next(app for app in data["apps"] if app["id"] == "ms-fonts")
        for value in ("ttf", ["Bad Name"], ["veyon>=x"], ["-y"]):
            fonts["needs_apt"] = value
            with self.subTest(value), self.assertRaises(CatalogError):
                parse_catalog(data)

    def test_the_child_says_it_in_json_and_a_failure_hides_nothing(self) -> None:
        with patch.object(subprocess, "run", return_value=types.SimpleNamespace(stdout='[["vlc", "app", "archive"]]')), \
                patch.dict("os.environ", {"CARAMOS_APP_CENTER_FAKE_HELPER": ""}):
            self.assertEqual({("vlc", "app"): ARCHIVE}, availability.ask())
        with patch.object(subprocess, "run", side_effect=subprocess.TimeoutExpired("x", 1)), \
                patch.dict("os.environ", {"CARAMOS_APP_CENTER_FAKE_HELPER": ""}), patch("sys.stderr"):
            self.assertEqual({}, availability.ask())

    def test_the_child_runs(self) -> None:
        with tempfile.TemporaryDirectory() as home:
            done = subprocess.run([sys.executable, "-m", "caramos_app_center.availability"], capture_output=True, text=True,
                                  timeout=60, env={"PATH": "/usr/bin:/bin", "HOME": home, "PYTHONPATH": str(base.DIST),
                                                   "CARAMOS_APP_CENTER_DATA": str(base.DATA)})
        self.assertEqual(0, done.returncode, done.stderr)
        self.assertIsInstance(json.loads(done.stdout), list)


@base.NEEDS_DISPLAY
class PageTests(base.GtkCase):
    def view(self, unavailable: dict):
        view = base.SearchViewTests.view(self, unavailable=lambda: unavailable, on_source_action=lambda *_args: None)
        return view

    def test_the_page_says_why_and_has_no_install(self) -> None:
        for app, why, words in ((KY_SO, CARAMOS, "is not ready for this version of CaramOS yet"),
                                (CATALOG.app("remmina"), ARCHIVE, "The software archive of this version of CaramOS"),
                                (CATALOG.app("docker"), RELEASE, "does not know yet where to download Docker")):
            with self.subTest(app.id):
                gone = {(app.id, sources.OWN): why}
                view = self.view(gone)
                page = view.open_catalog_app(app)
                self.assertNotIn("Install", self.buttons(page))
                self.assertIn("Cannot be installed", self.labels(page))
                self.assertTrue(any(words in text for text in self.labels(page)), self.labels(page))
                gone.clear()   # the archive has it now
                view.refresh_available()
                self.assertIn("Install", self.buttons(page))
                self.assertNotIn("Cannot be installed", self.labels(page))
                self.assertFalse(any(words in text for text in self.labels(page)))

    def test_an_installed_app_keeps_open_and_remove(self) -> None:
        view = self.view({(KY_SO.id, sources.OWN): CARAMOS})
        self.installed_ids.add(KY_SO.id)
        page = view.open_catalog_app(KY_SO)
        self.assertIn("Remove", self.buttons(page))
        self.assertNotIn("Cannot be installed", self.labels(page))

    def test_a_file_that_lacks_something_names_the_release_of_this_computer(self) -> None:
        """The page of a .deb that apt refuses: "a version made for Ubuntu ..." is this computer's own."""

        from caramos_app_center.ui.filepage import problem_text

        look = types.SimpleNamespace(problem="unmet", deb=None)
        for codename, number in (("noble", "24.04"), ("resolute", "26.04")):
            with self.subTest(codename), patch.object(ubuntu, "codename", lambda name=codename: name):
                self.assertTrue(problem_text(look).endswith(f" A version made for Ubuntu {number} may work."))
        with patch.object(ubuntu, "codename", lambda: "plucky"):
            self.assertNotIn("Ubuntu", problem_text(look))

    def test_only_the_missing_source_has_no_install(self) -> None:
        view = self.view({("gimp", sources.UBUNTU_KEY): ARCHIVE})
        page = view.open_catalog_app(GIMP)
        self.assertIn("Install", self.buttons(page))   # Flathub, which is chosen
        choice = next(w for w in self.widgets(page, self.Gtk.Box) if type(w).__name__ == "SourceChoice")
        next(row for row in choice.rows if row.source.key == sources.UBUNTU_KEY).check.set_active(True)
        self.assertNotIn("Install", self.buttons(page))
        self.assertIn("Cannot be installed", self.labels(page))

    def test_the_tile_has_no_install_either(self) -> None:
        gone = {(KY_SO.id, sources.OWN): CARAMOS}
        view = self.view(gone)
        view.search(KY_SO.name)

        def tile():
            return next((t for t in self.widgets(view, self.AppTile) if getattr(t, "app", None) == KY_SO), None)

        base.wait_for(lambda: tile() is not None)
        self.assertEqual([], self.buttons(tile()))
        self.assertIn("Cannot be installed", self.labels(tile()))
        gone.clear()
        view.refresh_available()
        self.assertEqual(["Install"], self.buttons(tile()))

    def test_the_picker_does_not_tick_it(self) -> None:
        from caramos_app_center.ui.wizard import WizardView

        step = CATALOG.steps[0]
        app_id = step.apps[0]
        picker = WizardView(CATALOG, set(), on_install=lambda ids: None, on_remove=lambda app: None,
                            on_finish=lambda: None, on_later=None, unavailable={app_id: ARCHIVE})
        row = next(row for row in picker.choice_rows[step.id] if row.app.id == app_id)
        self.assertNotIn(app_id, picker.selected_ids())
        self.assertFalse(row.check.get_sensitive() or row.check.get_active() or row.get_activatable())
        self.assertIn("Cannot be installed", self.labels(row))


@base.NEEDS_DISPLAY
class WindowTests(base.WindowSearchTests):
    """The window: an Install waits for apt's answer, and never gets to the password for an app apt does not have."""

    def setUp(self) -> None:
        super().setUp()
        self.started: list = []
        self.window._start_install = lambda apps, action, after, *args, **kwargs: self.started.append(
            ([app.id for app in apps], action))

    def test_an_install_waits_for_the_answer(self) -> None:
        for click in (lambda: self.window._store_action(CATALOG.app("remmina"), "install"),
                      lambda: self.window._install_from_wizard(["caramos-ky-so", "remmina"])):
            self.window._asking_apt = True
            self.started.clear()
            click()
            click()   # nothing is seen to happen yet, so a person clicks again: one install
            self.assertEqual([], self.started)
            self.window._on_availability({("caramos-ky-so", sources.OWN): CARAMOS})
            self.assertEqual([(["remmina"], "install")], self.started)
        self.window._asking_apt = True
        self.window._install_from_wizard(["caramos-ky-so"])
        self.window._on_availability({("caramos-ky-so", sources.OWN): CARAMOS})
        self.assertEqual([(["remmina"], "install")], self.started)

    def test_on_caramos_1_nothing_is_asked_and_an_install_starts_at_once(self) -> None:
        with patch.object(ubuntu, "codename", lambda: "noble"), \
                patch.object(availability, "ask", side_effect=AssertionError("apt was asked")):
            self.window._ask_apt()
            self.window._store_action(CATALOG.app("caramos-ky-so"), "install")
        self.assertEqual([(["caramos-ky-so"], "install")], self.started)

    def test_an_app_apt_does_not_have_opens_its_page(self) -> None:
        self.window._on_availability({("remmina", sources.OWN): ARCHIVE, ("gimp", sources.UBUNTU_KEY): ARCHIVE})
        self.window._store_action(CATALOG.app("remmina"), "install")
        self.assertEqual([], self.started)
        page = self.window.search_view.navigation.get_visible_page()
        self.assertEqual("Remmina", page.get_title())
        self.assertNotIn("Install", self.buttons(page))
        ubuntu_gimp = sources.by_key(sources.sources_of(GIMP), sources.UBUNTU_KEY)
        self.window._source_action(GIMP, ubuntu_gimp, "install", None)
        self.assertEqual([], self.started)
        self.window._store_action(CATALOG.app("remmina"), "remove")   # removing asks nothing of apt's sources
        self.assertEqual("Remmina", page.get_title())

    def test_the_picker_is_drawn_again(self) -> None:
        self.window._on_detected(set())
        first = self.window.wizard
        self.window._on_availability({})
        self.assertIs(first, self.window.wizard)
        self.window._on_availability({("caramos-ky-so", sources.OWN): CARAMOS})
        self.assertIsNot(first, self.window.wizard)
        self.assertEqual({"caramos-ky-so": CARAMOS}, self.window.wizard.unavailable)


# Only this file's own cases: the ones inherited from the search tests run there.
for _name in [n for n in dir(base.WindowSearchTests) if n.startswith("test_")]:
    setattr(WindowTests, _name, None)


if __name__ == "__main__":
    unittest.main()
