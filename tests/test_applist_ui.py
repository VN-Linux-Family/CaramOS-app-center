"""Install like this computer (applist_flow.py, ui/applist_page.py, ui/applist_actions.py): the export and the import
of an app list, also by double-clicking the file. The logic without GTK runs everywhere; the pages skip without a
display. Tests run without a .mo file, so they assert the English msgids."""

from __future__ import annotations

import json
import os
import tempfile
import threading
import unittest
import xml.etree.ElementTree as ET
from dataclasses import replace
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import Mock, patch

import display_lock  # noqa: F401 - one test run at a time on this X server (display_lock.py)
from caramos_app_center import applist, applist_flow
from caramos_app_center.catalog import load_catalog
from caramos_app_center.flathub import FlathubApp, FlathubError
from caramos_app_center.model import Entry, Kind, Origin, Tab

ROOT = Path(__file__).parents[1]
DIST = ROOT / "usr/lib/python3/dist-packages"
DATA = ROOT / "usr/share/caramos-app-center"
CATALOG = load_catalog(DATA / "catalog.json", DATA / "recipes")
MB = 1000 * 1000


def entry(id, origin, **kw):
    return Entry(id=id, name=kw.pop("name", id), kind=Kind.APP, tab=Tab.YOURS, section="windows", origin=origin, **kw)


def document(**over) -> str:
    base = {"format": "caramos-apps", "version": 1, "exported": "2026-12-05T10:00:00+07:00", "caramos": "1.5.4",
            "edition": "cinnamon", "catalog": [], "flathub": [], "apt": []}
    base.update(over)
    return json.dumps(base)


def flathub_info(app_id: str, size: int = 80 * MB, name: str = "") -> FlathubApp:
    return FlathubApp(id=app_id, name=name or app_id, summary="A summary.", developer="", licence="", free=None,
                      icon_url="", homepage="", download_size=size, installed_size=size, runtime="", verified=False,
                      end_of_life=False)


class LauncherTests(unittest.TestCase):
    def test_app_list_argument(self) -> None:
        from caramos_app_center.ui import app

        self.assertEqual("/tmp/a.caramos-apps", app.parse_args(["--app-list", "/tmp/a.caramos-apps"]).app_list)
        self.assertIsNone(app.parse_args([]).app_list)
        self.assertIsNone(app.parse_args(["--windows-file", "/tmp/a.exe"]).app_list)
        source = (DIST / "caramos_app_center/ui/app.py").read_text(encoding="utf-8")
        # A second launch (double-clicking another file) reaches the running window, as a Windows file does.
        self.assertIn('("open-app-list", open_app_list)', source)
        self.assertIn('application.activate_action("open-app-list", GLib.Variant("s", app_list))', source)

    def test_mime_and_desktop_files(self) -> None:
        mime = ET.parse(ROOT / "usr/share/mime/packages/caramos-app-center.xml").getroot()
        ns = "{http://www.freedesktop.org/standards/shared-mime-info}"
        kind = mime.find(f"{ns}mime-type")
        self.assertEqual("application/x-caramos-apps", kind.get("type"))
        self.assertEqual("*.caramos-apps", kind.find(f"{ns}glob").get("pattern"))
        self.assertEqual("application/json", kind.find(f"{ns}sub-class-of").get("type"))
        comments = {c.get("{http://www.w3.org/XML/1998/namespace}lang", "en"): c.text for c in kind.findall(f"{ns}comment")}
        self.assertEqual({"en", "vi"}, set(comments))
        self.assertTrue(all(comments.values()))
        desktop = (ROOT / "usr/share/applications/caramos-app-center-app-list.desktop").read_text(encoding="utf-8")
        lines = desktop.splitlines()
        self.assertIn("NoDisplay=true", lines)
        self.assertIn("MimeType=application/x-caramos-apps;", lines)
        self.assertIn("Exec=caramos-app-center --app-list %f", lines)
        install = (ROOT / "debian/install").read_text(encoding="utf-8")
        self.assertIn("usr/share/mime/packages/caramos-app-center.xml usr/share/mime/packages/", install)
        self.assertIn("usr/share/applications/caramos-app-center-app-list.desktop usr/share/applications/", install)


class ReadFileTests(unittest.TestCase):
    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)

    def write(self, data, name="list.caramos-apps") -> str:
        path = self.folder / name
        path.write_bytes(data if isinstance(data, bytes) else data.encode("utf-8"))
        return str(path)

    def test_reads_a_good_list(self) -> None:
        result = applist_flow.read_file(self.write(document(catalog=["onlyoffice"], apt=["git"])))
        self.assertEqual((["onlyoffice"], ["git"], "1.5.4", "cinnamon"),
                         (result.catalog, result.apt, result.caramos, result.edition))

    def test_hostile_files_are_refused_not_crashed_on(self) -> None:
        for data in (b"", b"\xff\xfe\x00 not text", b"[1, 2]", b"{" * 5000, document(apt=["-o"]).encode(),
                     document(catalog=["../x"]).encode(), b"x" * (applist.MAX_BYTES + 10),
                     document(apt=[f"p{i}" for i in range(applist.MAX_ITEMS + 1)]).encode()):
            with self.subTest(data[:20]), self.assertRaises(applist.AppListError):
                applist_flow.read_file(self.write(data))

    def test_reads_at_most_the_cap(self) -> None:
        # A file that is endless is never read whole: the cap plus one byte is enough to say it is too big.
        reads = []

        class Endless:
            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

            def read(self, count):
                reads.append(count)
                return b"x" * count

        with patch.object(applist_flow, "_open", lambda path: Endless()), patch.object(applist_flow, "_is_file",
                                                                                         lambda path: True):
            with self.assertRaises(applist.AppListError):
                applist_flow.read_file("/dev/zero")
        self.assertEqual([applist.MAX_BYTES + 1], reads)

    def test_missing_and_special_files(self) -> None:
        with self.assertRaises(OSError):
            applist_flow.read_file(str(self.folder / "nothing.caramos-apps"))
        with self.assertRaises(OSError):
            applist_flow.read_file(str(self.folder))   # a folder
        fifo = self.folder / "pipe"
        os.mkfifo(fifo)
        with self.assertRaises(OSError):   # would block for ever if it were opened
            applist_flow.read_file(str(fifo))


class TextTests(unittest.TestCase):
    def test_reason_sentences(self) -> None:
        self.assertEqual("Not in this computer's software sources.", applist_flow.reason_text("not-in-archive"))
        self.assertEqual("Installing it would remove part of the system.", applist_flow.reason_text("would-remove"))
        self.assertEqual("The App Center does not know this app.", applist_flow.reason_text("unknown-app"))
        # Whatever else (simulation-failed, a code of a later version) still says something plain.
        self.assertTrue(applist_flow.reason_text("simulation-failed"))
        self.assertTrue(applist_flow.reason_text("something-new"))

    def test_the_sentence_about_where_the_list_comes_from(self) -> None:
        lst = applist.parse_list(document())
        self.assertEqual("This backup comes from a CaramOS 1.5.4 computer (Cinnamon), made on 2026-12-05.",
                         applist_flow.intro_text(lst))
        with patch.object(applist_flow, "prefers_vietnamese", lambda: True):
            self.assertIn("5/12/2026", applist_flow.intro_text(lst))
        xfce = applist.parse_list(document(edition="xfce"))
        self.assertIn("(Xfce)", applist_flow.intro_text(xfce))
        # What the file does not say, or says in a form that is not a date, is not invented.
        for odd in (dict(edition=""), dict(caramos=""), dict(exported="yesterday"), dict(exported="")):
            with self.subTest(odd):
                self.assertEqual("This backup comes from another CaramOS computer.",
                                 applist_flow.intro_text(applist.parse_list(document(**odd))))

    def test_a_backup_of_this_computer_says_so(self) -> None:
        # Owner check 13/12: a backup made on the computer in use looked like one from another computer.
        lst = applist.parse_list(document())
        self.assertEqual("A backup of this computer, made on 2026-12-05.",
                         applist_flow.intro_text(lst, this_computer=True))
        self.assertEqual("A backup of this computer.",
                         applist_flow.intro_text(applist.parse_list(document(exported="")), this_computer=True))

    def test_hint_and_button_count_the_checked_apps(self) -> None:
        self.assertEqual("1 app", applist_flow.hint_text(1, None))
        self.assertEqual("12 apps", applist_flow.hint_text(12, None))
        self.assertEqual("12 apps, about 2.4 GB", applist_flow.hint_text(12, 2_400 * MB))
        with patch("caramos_app_center.plan.prefers_vietnamese", lambda: True):
            self.assertEqual("12 apps, about 2,4 GB", applist_flow.hint_text(12, 2_400 * MB))
        self.assertEqual("Install 1 app", applist_flow.button_text(1))
        self.assertEqual("Install 12 apps", applist_flow.button_text(12))
        self.assertEqual("Install 0 apps", applist_flow.button_text(0))


class ExportTests(unittest.TestCase):
    ENTRIES = [entry("catalog:onlyoffice", Origin.CATALOG, catalog_id="onlyoffice", user_installed=True),
               entry("flatpak:org.kde.krita", Origin.FLATHUB, flatpak_id="org.kde.krita", user_installed=True),
               entry("deb:nginx", Origin.DISTRO, packages=("nginx", "nginx-common"), user_installed=True),
               entry("deb:vim", Origin.DISTRO, packages=("vim",), user_installed=False),
               # A Flatpak runtime comes with its apps; a library the person installed is kept, in the System tab too.
               replace(entry("flatpak:org.freedesktop.Platform", Origin.FLATHUB, flatpak_id="org.freedesktop.Platform",
                             user_installed=True), tab=Tab.SYSTEM, kind=Kind.LIBRARY),
               replace(entry("deb:libfoo", Origin.DISTRO, packages=("libfoo1",), user_installed=True),
                       tab=Tab.SYSTEM, kind=Kind.LIBRARY)]

    def test_export_document_is_the_applist_json(self) -> None:
        seen = []
        text, count = applist_flow.export_document(
            self.ENTRIES, now=datetime(2026, 12, 5, 10, 0, tzinfo=timezone.utc), environ={"XDG_CURRENT_DESKTOP": "XFCE"},
            run=lambda args: seen.append(args) or "1.5.4.4-0caramos2\n", read_states=lambda: {"nginx-common"})
        data = json.loads(text)
        self.assertEqual((["onlyoffice"], ["org.kde.krita"], ["libfoo1", "nginx"], "1.5.4.4", "xfce"),
                         (data["catalog"], data["flathub"], data["apt"], data["caramos"], data["edition"]))
        self.assertNotIn("org.freedesktop.Platform", text)
        self.assertEqual(4, count)
        self.assertIn('\n  "format": "caramos-apps"', text)   # indent 2
        self.assertTrue(text.endswith("}\n"))
        self.assertEqual(data, applist.export_list(self.ENTRIES, caramos="1.5.4.4", edition="xfce",
                                                   now=datetime(2026, 12, 5, 10, 0, tzinfo=timezone.utc),
                                                   automatic={"nginx-common"}))
        applist.parse_list(text)   # what is written can be read back

    def test_an_app_of_several_packages_counts_once(self) -> None:
        # openssh-client and openssh-server are one "SSH connections": the toast says what the install page shows.
        entries = [*self.ENTRIES, entry("deb:openssh", Origin.DISTRO, packages=("openssh-client", "openssh-server"),
                                        user_installed=True)]
        text, count = applist_flow.export_document(
            entries, now=datetime(2026, 12, 5, 10, 0, tzinfo=timezone.utc), environ={},
            run=lambda args: "1.5.4.7-0caramos1\n", read_states=lambda: {"nginx-common"})
        self.assertEqual(["libfoo1", "nginx", "openssh-client", "openssh-server"], json.loads(text)["apt"])
        self.assertEqual(5, count)
        # An entry whose packages apt all pulled in writes nothing and counts nothing.
        pulled = [entry("deb:git", Origin.DISTRO, packages=("git",), user_installed=True)]
        self.assertEqual(0, applist.export_count(pulled, {"git"}))

    def test_automatic_packages_come_from_apts_extended_states(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            states = Path(folder) / "extended_states"
            states.write_text("Package: nginx-common\nArchitecture: amd64\nAuto-Installed: 1\n\n"
                              "Package: git\nArchitecture: amd64\nAuto-Installed: 0\n", encoding="utf-8")
            self.assertEqual({"nginx-common"}, applist_flow.read_automatic(states))
            # Unreadable: every package counts as chosen, nothing breaks.
            self.assertEqual(set(), applist_flow.read_automatic(Path(folder) / "none"))

    def test_what_a_recipe_installed_for_its_app_is_left_out(self) -> None:
        # HeidiSQL's recipe installs six libraries; apt counts them as chosen and they stay after HeidiSQL goes. The
        # backup listed them as five apps (VM check 13/12): they are left out like what apt pulled in.
        with tempfile.TemporaryDirectory() as folder:
            specs = Path(folder)
            (specs / "heidisql.json").write_text('{"kind": "archive", "needs": ["libqt5pas1", "libpq5"]}',
                                                 encoding="utf-8")
            (specs / "tabby.json").write_text('{"kind": "appimage", "needs": ["libfuse2t64"]}', encoding="utf-8")
            (specs / "broken.json").write_text("{", encoding="utf-8")
            (specs / "odd.json").write_text('{"needs": "zstd"}', encoding="utf-8")
            self.assertEqual({"libqt5pas1", "libpq5", "libfuse2t64"}, applist_flow.recipe_needs(specs))
        libraries = [replace(entry(f"deb:{name}", Origin.DISTRO, packages=(name,), user_installed=True),
                             tab=Tab.SYSTEM, kind=Kind.LIBRARY) for name in ("libqt5pas1", "libpq5")]
        text, count = applist_flow.export_document(
            [*self.ENTRIES, *libraries], now=datetime(2026, 12, 5, 10, 0, tzinfo=timezone.utc), environ={},
            run=lambda args: "1.5.4.7-0caramos1\n", read_states=lambda: {"nginx-common"},
            read_needs=lambda: {"libqt5pas1", "libpq5"})
        self.assertEqual(["libfoo1", "nginx"], json.loads(text)["apt"])
        self.assertEqual(4, count)


class SaveExportTests(unittest.TestCase):
    """applist_flow.save_export (final review F12): the .caramos-apps name, and a write in one step."""

    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)

    def names(self) -> list[str]:
        return sorted(path.name for path in self.folder.iterdir())

    def test_a_name_without_the_extension_gets_it(self) -> None:
        written = applist_flow.save_export(str(self.folder / "may-phong-lab"), '{"a": 1}\n')
        self.assertEqual(str(self.folder / "may-phong-lab.caramos-apps"), written)
        self.assertEqual(["may-phong-lab.caramos-apps"], self.names())   # no temporary file left
        self.assertEqual('{"a": 1}\n', Path(written).read_text(encoding="utf-8"))
        self.assertEqual("/x/List.CARAMOS-APPS", applist_flow.export_path("/x/List.CARAMOS-APPS"))
        self.assertEqual("/x/list.json.caramos-apps", applist_flow.export_path("/x/list.json"))

    def test_the_confirmed_name_is_replaced(self) -> None:
        target = self.folder / "list.caramos-apps"
        target.write_text("old", encoding="utf-8")
        self.assertEqual(str(target), applist_flow.save_export(str(target), "new"))
        self.assertEqual(("new", ["list.caramos-apps"]), (target.read_text(encoding="utf-8"), self.names()))

    def test_an_added_extension_never_replaces_a_file_nobody_confirmed(self) -> None:
        (self.folder / "list.caramos-apps").write_text("old", encoding="utf-8")
        written = applist_flow.save_export(str(self.folder / "list"), "new")
        self.assertEqual(str(self.folder / "list (2).caramos-apps"), written)
        self.assertEqual("old", (self.folder / "list.caramos-apps").read_text(encoding="utf-8"))
        self.assertEqual("new", Path(written).read_text(encoding="utf-8"))

    def test_a_failed_write_leaves_the_old_file_whole_and_no_temporary_file(self) -> None:
        target = self.folder / "list.caramos-apps"
        target.write_text("old", encoding="utf-8")
        with patch.object(applist_flow.os, "replace", side_effect=OSError("disk full")):
            with self.assertRaises(OSError):
                applist_flow.save_export(str(target), "new")
        self.assertEqual(("old", ["list.caramos-apps"]), (target.read_text(encoding="utf-8"), self.names()))
        with self.assertRaises(OSError):
            applist_flow.save_export(str(self.folder / "no" / "such" / "list.caramos-apps"), "new")


class SizeTests(unittest.TestCase):
    PLAN = applist.ImportPlan(catalog=["onlyoffice"], flathub=["org.kde.krita"], apt=["git"], present=[],
                              impossible=[])

    def test_sizes_add_the_catalog_flathub_and_apt(self) -> None:
        sizes = applist_flow.item_sizes(self.PLAN, CATALOG, {"org.kde.krita": 200 * MB}, {"git": 5 * MB})
        keys = [applist_flow.item_key(kind, name) for kind, name in
                (("catalog", "onlyoffice"), ("flathub", "org.kde.krita"), ("apt", "git"))]
        self.assertEqual(CATALOG.apps["onlyoffice"].size_mb * MB, sizes[keys[0]])
        self.assertEqual(CATALOG.apps["onlyoffice"].size_mb * MB + 205 * MB, applist_flow.size_total(sizes, keys))
        self.assertEqual(5 * MB, applist_flow.size_total(sizes, keys[2:]))

    def test_one_unknown_size_hides_the_total(self) -> None:
        for flathub, apt in (({}, {"git": 1}), ({"org.kde.krita": 1}, {}), ({"org.kde.krita": 1}, None),
                             (None, {"git": 1})):
            sizes = applist_flow.item_sizes(self.PLAN, CATALOG, flathub, apt)
            self.assertIsNone(applist_flow.size_total(sizes, list(sizes)), (flathub, apt))
        # Only what is ticked counts: without the unknown one, the rest is known.
        sizes = applist_flow.item_sizes(self.PLAN, CATALOG, {}, {"git": 5 * MB})
        self.assertEqual(5 * MB, applist_flow.size_total(sizes, [applist_flow.item_key("apt", "git")]))
        self.assertEqual(0, applist_flow.size_total(sizes, []))

    def test_a_flathub_app_without_a_size_is_unknown(self) -> None:
        info = {"org.kde.krita": flathub_info("org.kde.krita", size=0)}
        self.assertEqual({}, applist_flow.flathub_sizes(info))
        self.assertEqual({"org.kde.krita": 80 * MB},
                         applist_flow.flathub_sizes({"org.kde.krita": flathub_info("org.kde.krita"), "gone": None}))

    def test_flathub_is_asked_for_each_app_and_a_failure_is_only_unknown(self) -> None:
        asked = []

        def fetch(app_id):
            asked.append(app_id)
            if app_id == "gone":
                raise FlathubError("not-found")
            if app_id == "odd":
                raise ValueError("a bug in the answer")
            return flathub_info(app_id)

        answers = applist_flow.fetch_flathub(["a.b.C", "gone", "odd"], fetch)
        self.assertEqual(["a.b.C", "gone", "odd"], sorted(asked))
        self.assertEqual((True, None, None), (answers["a.b.C"] is not None, answers["gone"], answers["odd"]))

    def test_apt_sizes_come_from_the_scan_module_in_a_child(self) -> None:
        calls = []

        def run(args):
            calls.append(args)
            return '{"git": 5000000, "vim": 1}'

        self.assertEqual({"git": 5_000_000, "vim": 1}, applist_flow.apt_sizes(["git", "vim"], run))
        command = calls[0]
        self.assertEqual(["nice", "-n", "10"], command[:3])
        self.assertEqual(["-m", "caramos_app_center.inventory", "--apt-sizes", "git", "vim"], command[4:])
        self.assertEqual({}, applist_flow.apt_sizes([], run))
        self.assertEqual(1, len(calls))   # nothing to ask, nothing started

    def test_a_bad_answer_of_the_child_is_unknown(self) -> None:
        for text in ("", "not json", "[1]", '{"git": "big"}', '{"git": -1}', '{"git": true}'):
            with self.subTest(text):
                self.assertIsNone(applist_flow.parse_apt_sizes(text))
        self.assertIsNone(applist_flow.apt_sizes(["git"], lambda args: ""))


class PlanHelpersTests(unittest.TestCase):
    PLAN = applist.ImportPlan(catalog=["onlyoffice", "zalo-full"], flathub=["org.kde.krita"], apt=["git", "vim"],
                              present=["firefox"], impossible=[("foo", "not-in-archive")])

    def test_unchecked_rows_leave_the_step(self) -> None:
        keep = {applist_flow.item_key("catalog", "zalo-full"), applist_flow.item_key("apt", "git")}
        plan = applist_flow.checked_plan(self.PLAN, keep)
        self.assertEqual((["zalo-full"], [], ["git"]), (plan.catalog, plan.flathub, plan.apt))
        self.assertEqual(("batch", ["install=zalo-full", "pkg-install=git"]), applist.import_step(plan))
        self.assertEqual((self.PLAN.present, self.PLAN.impossible), (plan.present, plan.impossible))

    def test_try_again_installs_what_failed(self) -> None:
        plan = applist_flow.retry_plan(self.PLAN, {"zalo-full", "vim", "org.kde.krita", "nothing"})
        self.assertEqual((["zalo-full"], ["org.kde.krita"], ["vim"]), (plan.catalog, plan.flathub, plan.apt))

    def test_names_of_what_is_already_there(self) -> None:
        entries = [entry("flatpak:org.kde.krita", Origin.FLATHUB, flatpak_id="org.kde.krita", name="Krita"),
                   entry("deb:git", Origin.DISTRO, packages=("git", "git-man"), name="Git")]
        plan = applist.ImportPlan([], [], [], present=["onlyoffice", "org.kde.krita", "git-man", "zzz"], impossible=[])
        names = applist_flow.present_names(plan, entries, CATALOG)
        self.assertEqual({"onlyoffice": CATALOG.apps["onlyoffice"].name, "org.kde.krita": "Krita", "git-man": "Git",
                          "zzz": "zzz"}, names)

    def test_a_package_row_for_the_install_page(self) -> None:
        app = applist_flow.package_app("git")
        self.assertEqual(("git", "git"), (app.id, app.name))

    def test_progress_rows_have_one_row_per_id(self) -> None:
        plan = applist.ImportPlan(["vlc"], ["org.kde.krita"], ["vlc", "git"], [], [])   # "vlc" twice: one row
        apps = applist_flow.install_apps(plan, CATALOG, {"org.kde.krita": "Krita"})
        self.assertEqual(["vlc", "org.kde.krita", "git"], [app.id for app in apps])
        self.assertEqual("Krita", apps[1].name)
        self.assertEqual(CATALOG.apps["vlc"].name, apps[0].name)


class FakeBackendTests(unittest.TestCase):
    def test_the_development_stand_ins_touch_nothing(self) -> None:
        from caramos_app_center import fake_helper

        self.assertEqual({"missing-tool": "not-in-archive", "removes-things": "would-remove"},
                         fake_helper.fake_simulate(["git", "missing-tool", "removes-things"]))
        self.assertEqual({"git": 5_000_000}, fake_helper.fake_apt_sizes(["git"]))
        self.assertEqual("Krita", fake_helper.fake_flathub("org.kde.krita").name)
        with self.assertRaises(FlathubError):
            fake_helper.fake_flathub("org.example.Gone")


@unittest.skipUnless(os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY"), "needs a display")
class PageTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        import gi

        gi.require_version("Gtk", "4.0")
        gi.require_version("Adw", "1")
        from gi.repository import Adw, Gtk

        if not Gtk.init_check():
            raise unittest.SkipTest("no display")
        Adw.init()
        cls.Adw, cls.Gtk = Adw, Gtk

    def setUp(self) -> None:
        patcher = patch.dict(os.environ, {"LANGUAGE": "en_US:en"})
        patcher.start()
        self.addCleanup(patcher.stop)

    def labels(self, widget) -> list[str]:
        found = []
        child = widget.get_first_child()
        while child is not None:
            if isinstance(child, self.Gtk.Label):
                found.append(child.get_label())
            found += self.labels(child)
            child = child.get_next_sibling()
        return found

    def all(self, widget, kind, out=None) -> list:
        out = [] if out is None else out
        if isinstance(widget, kind):
            out.append(widget)
        child = widget.get_first_child()
        while child is not None:
            self.all(child, kind, out)
            child = child.get_next_sibling()
        return out

    def page(self, plan, app_list=None, **kwargs):
        from caramos_app_center.ui.applist_page import ImportPage

        self.installed: list = []
        self.cancelled: list = []
        app_list = app_list or applist.parse_list(document())
        return ImportPage(plan, app_list, CATALOG, on_install=self.installed.append,
                          on_cancel=lambda: self.cancelled.append(True), **kwargs)

    def button(self, page, label):
        return next(b for b in self.all(page, self.Gtk.Button) if b.get_label() == label)

    PLAN = applist.ImportPlan(catalog=["onlyoffice", "vlc"], flathub=["org.kde.krita"], apt=["git"],
                              present=["firefox", "gimp"],
                              impossible=[("foo", "not-in-archive"), ("bar", "would-remove"), ("baz", "unknown-app")])

    def test_import_page_sections_and_button_label(self) -> None:
        page = self.page(self.PLAN)
        labels = self.labels(page)
        for text in ("Install from a backup", "Will be installed", "Already on this computer", "Cannot be installed",
                     "This backup comes from a CaramOS 1.5.4 computer (Cinnamon), made on 2026-12-05.",
                     "Not in this computer's software sources.", "Installing it would remove part of the system.",
                     "The App Center does not know this app.", "2 apps", "3 apps"):
            self.assertIn(text, labels)
        self.assertIn("4 apps", labels)   # the hint of the install section: sizes of Flathub and apt not known yet
        self.assertEqual(4, len(page.checks))
        self.assertTrue(all(check.get_active() for check in page.checks.values()))
        button = self.button(page, "Install 4 apps")
        self.assertTrue(button.get_sensitive())
        self.assertIn("suggested-action", button.get_css_classes())
        self.assertIn("tinted", self.button(page, "Cancel").get_css_classes())
        button.emit("clicked")
        self.assertEqual(1, len(self.installed))
        chosen = self.installed[0]
        self.assertEqual((["onlyoffice", "vlc"], ["org.kde.krita"], ["git"]), (chosen.catalog, chosen.flathub, chosen.apt))
        self.button(page, "Cancel").emit("clicked")
        self.assertEqual([True], self.cancelled)

    def test_unchecking_changes_the_button_and_zero_disables_it(self) -> None:
        page = self.page(self.PLAN)
        page.checks[applist_flow.item_key("apt", "git")].set_active(False)
        self.assertTrue(self.button(page, "Install 3 apps").get_sensitive())
        self.assertIn("3 apps", self.labels(page))
        for check in page.checks.values():
            check.set_active(False)
        button = self.button(page, "Install 0 apps")
        self.assertFalse(button.get_sensitive())
        button.emit("clicked")   # even when something clicks an insensitive button, nothing is sent
        self.assertEqual([], self.installed)
        page.checks[applist_flow.item_key("catalog", "vlc")].set_active(True)
        button = self.button(page, "Install 1 app")
        button.emit("clicked")
        self.assertEqual((["vlc"], [], []), (self.installed[0].catalog, self.installed[0].flathub, self.installed[0].apt))

    def test_the_size_shows_once_everything_is_known(self) -> None:
        page = self.page(self.PLAN)
        page.set_details({"org.kde.krita": flathub_info("org.kde.krita", name="Krita")}, None)
        self.assertIn("Krita", self.labels(page))
        self.assertNotIn("org.kde.krita", self.labels(page))
        self.assertTrue(any(text.startswith("4 apps") and "about" not in text for text in self.labels(page)))
        page.set_details({"org.kde.krita": flathub_info("org.kde.krita", name="Krita")}, {"git": 5 * MB})
        hint = next(text for text in self.labels(page) if text.startswith("4 apps, about"))
        # Unticking the apt app takes its size out of the sentence.
        page.checks[applist_flow.item_key("apt", "git")].set_active(False)
        self.assertNotEqual(hint, next(text for text in self.labels(page) if text.startswith("3 apps, about")))

    def test_a_flathub_app_that_flathub_does_not_know_keeps_its_id_and_no_size(self) -> None:
        page = self.page(self.PLAN)
        page.set_details({"org.kde.krita": None}, {"git": 5 * MB})
        self.assertIn("org.kde.krita", self.labels(page))
        self.assertIn("4 apps", self.labels(page))

    def test_an_app_that_is_several_packages_is_listed_once(self) -> None:
        plan = applist.ImportPlan(["vlc"], [], [], present=["nginx", "nginx-common", "firefox"], impossible=[])
        page = self.page(plan, names={"nginx": "nginx", "nginx-common": "nginx", "firefox": "Firefox"})
        labels = self.labels(page)
        self.assertEqual(1, labels.count("nginx"))
        self.assertEqual(["nginx", "Firefox"], [l for l in labels if l in ("nginx", "Firefox")])
        self.assertIn("2 apps", labels)

    def test_nothing_to_install_is_one_line_and_close(self) -> None:
        # Owner check 13/12: the page said everything was here, listed it again under "Already on this computer" and
        # still showed a dimmed "Install 0 apps". One line and Close now.
        page = self.page(applist.ImportPlan([], [], [], present=["firefox", "gimp"], impossible=[]),
                         this_computer=True)
        labels = self.labels(page)
        self.assertIn("A backup of this computer, made on 2026-12-05.", labels)
        self.assertIn("Everything in this backup is already on this computer.", labels)
        for gone in ("Will be installed", "Already on this computer", "Cannot be installed", "Cancel"):
            self.assertNotIn(gone, labels)
        visible = [b.get_label() for b in self.all(page, self.Gtk.Button) if b.get_label() and b.get_visible()]
        self.assertEqual([], [text for text in visible if text.startswith("Install")])
        close = self.button(page, "Close")
        self.assertIn("suggested-action", close.get_css_classes())
        close.emit("clicked")
        self.assertEqual([True], self.cancelled)
        self.assertEqual([], self.installed)

    def test_nothing_installable_lists_why_and_closes(self) -> None:
        page = self.page(applist.ImportPlan([], [], [], present=["firefox"], impossible=[("foo", "not-in-archive")]))
        labels = self.labels(page)
        self.assertIn("Cannot be installed", labels)
        self.assertIn("Already on this computer", labels)
        self.assertNotIn("Everything in this backup is already on this computer.", labels)
        visible = [b.get_label() for b in self.all(page, self.Gtk.Button) if b.get_label() and b.get_visible()]
        self.assertEqual(["Close"], [text for text in visible if text in ("Close", "Cancel") or
                                     text.startswith("Install")])

    def test_hostile_names_are_shown_as_plain_text(self) -> None:
        # Names passed the file's pattern, but the page never reads markup in them either.
        plan = applist.ImportPlan([], [], [], present=[], impossible=[("<b>x</b>", "not-in-archive")])
        page = self.page(plan)
        label = next(l for l in self.all(page, self.Gtk.Label) if l.get_label() == "<b>x</b>")
        self.assertFalse(label.get_use_markup())

    def test_status_loading_and_done_pages(self) -> None:
        from caramos_app_center.ui import applist_page

        status = applist_page.status_page("invalid", on_back=lambda: None)
        self.assertEqual("This file is not a CaramOS app backup", self.all(status, self.Adw.StatusPage)[0].get_title())
        self.assertIn("Back", [b.get_label() for b in self.all(status, self.Gtk.Button)])
        for kind in ("unreadable", "failed"):
            self.assertTrue(self.all(applist_page.status_page(kind, on_back=lambda: None), self.Adw.StatusPage)[0]
                            .get_title())
        self.assertIn("Checking the backup…", self.labels(applist_page.loading_page()))
        done = applist_page.done_page(3, 0, failed_list=None, on_close=lambda: None, on_retry=None, on_help=None)
        self.assertEqual("Installed 3 apps", self.all(done, self.Adw.StatusPage)[0].get_title())
        self.assertEqual(["Close"], [b.get_label() for b in self.all(done, self.Gtk.Button) if b.get_label()])
        failed = applist_page.done_page(2, 1, failed_list=self.Gtk.Box(), on_close=lambda: None,
                                        on_retry=lambda: None, on_help=lambda: None)
        self.assertEqual("1 app was not installed", self.all(failed, self.Adw.StatusPage)[0].get_title())
        self.assertEqual({"Ask for help", "Try again", "Close"},
                         {b.get_label() for b in self.all(failed, self.Gtk.Button) if b.get_label()})

    def test_the_done_page_sends_only_windowed_apps_to_the_start_menu_when_packages_came(self) -> None:
        from caramos_app_center.ui import applist_page

        for packages, count, expected in ((True, 1, "Apps with a window are in the Start menu."),
                                          (True, 3, "Apps with a window are in the Start menu."),
                                          (False, 1, "You can find it in the Start menu."),
                                          (False, 3, "You can find them in the Start menu.")):
            with self.subTest(packages=packages, count=count):
                done = applist_page.done_page(count, 0, failed_list=None, on_close=lambda: None, on_retry=None,
                                              on_help=None, has_packages=packages)
                self.assertEqual(expected, self.all(done, self.Adw.StatusPage)[0].get_description())


@unittest.skipUnless(os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY"), "needs a display")
class WindowFlowTests(unittest.TestCase):
    application = None

    @classmethod
    def setUpClass(cls) -> None:
        import gi

        gi.require_version("Gtk", "4.0")
        gi.require_version("Adw", "1")
        from gi.repository import Adw, Gio, GLib, Gtk

        if not Gtk.init_check():
            raise unittest.SkipTest("no display")
        Adw.init()
        cls.Adw, cls.GLib, cls.Gtk = Adw, GLib, Gtk
        cls.application = Adw.Application(application_id=f"net.vietnamlinuxfamily.CaramOSAppCenterAppList{os.getpid()}",
                                          flags=Gio.ApplicationFlags.NON_UNIQUE)
        cls.application.register(None)

    def setUp(self) -> None:
        from caramos_app_center.ui import window as window_module
        from caramos_app_center.ui.inventory_store import InventoryStore
        from caramos_app_center.ui import applist_actions

        self.window_module, self.actions_module = window_module, applist_actions
        home = tempfile.TemporaryDirectory()
        self.addCleanup(home.cleanup)
        self.home = Path(home.name)
        self.scans: list[dict] = []
        for patcher in (patch.dict(os.environ, {"LANGUAGE": "en_US:en", "HOME": home.name, "PYTHONPATH": str(DIST)}),
                        patch.object(InventoryStore, "load",
                                     lambda store, *, ram=False, updates="local": self.scans.append(
                                         {"ram": ram, "updates": updates})),
                        patch.object(window_module.MainWindow, "_detect_installed", lambda self: None),
                        patch.object(window_module.MainWindow, "_apps_api", lambda self: Mock()),
                        patch.object(window_module.MainWindow, "_count_help", lambda self: None),
                        patch.object(window_module.MainWindow, "_online", lambda self: True),
                        # After an install the window looks at this computer: not in a test.
                        patch.object(window_module, "installed_apps", lambda catalog: set()),
                        patch.object(window_module, "installed_flatpaks", lambda: set())):
            patcher.start()
            self.addCleanup(patcher.stop)
        self.files = Path(home.name)

    def window(self, entries=None, **kwargs):
        kwargs.setdefault("first_run", False)
        window = self.window_module.MainWindow(self.application, CATALOG, **kwargs)
        self.addCleanup(window.destroy)
        window.detected = True
        if entries is not None:
            window.inventory.inventory = self.inventory(entries)
        # Nothing reaches this computer or the network: simulations, Flathub and apt sizes are fakes.
        self.simulated: list = []
        window.app_lists.backend = lambda: self.actions_module.Backend(
            simulate=lambda packages: self.simulated.append(list(packages)) or {p: "not-in-archive" for p in packages
                                                                               if p.startswith("missing")},
            flathub=lambda app_id: flathub_info(app_id, name="Krita"), apt_sizes=lambda names: {n: MB for n in names})
        return window

    def wait(self, condition, seconds: float = 10.0) -> None:
        import time

        context = self.GLib.MainContext.default()
        deadline = time.monotonic() + seconds
        while not condition():
            self.assertLess(time.monotonic(), deadline, "timed out")
            if not context.iteration(False):
                time.sleep(0.005)

    def write(self, text: str, name="list.caramos-apps") -> str:
        path = self.files / name
        path.write_text(text, encoding="utf-8")
        return str(path)

    def toasts(self, window) -> list[str]:
        titles: list[str] = []
        window.toasts.add_toast = lambda toast: titles.append(toast.get_title())
        return titles

    def labels(self, widget) -> list[str]:
        found = []
        child = widget.get_first_child()
        while child is not None:
            if isinstance(child, self.Gtk.Label):
                found.append(child.get_label())
            found += self.labels(child)
            child = child.get_next_sibling()
        return found

    def buttons(self, widget, out=None):
        out = [] if out is None else out
        if isinstance(widget, self.Gtk.Button):
            out.append(widget)
        child = widget.get_first_child()
        while child is not None:
            self.buttons(child, out)
            child = child.get_next_sibling()
        return out

    def page(self, window):
        return window.stack.get_child_by_name("applist")

    def test_menu_items_are_enabled(self) -> None:
        window = self.window()
        self.assertTrue(window.lookup_action("export-list").get_enabled())
        self.assertTrue(window.lookup_action("import-list").get_enabled())

    def test_a_broken_file_shows_a_status_page_and_installs_nothing(self) -> None:
        window = self.window([])
        started = []
        window._start_install = lambda *args, **kwargs: started.append(args)
        for text in ("not json at all", '{"format": "something-else"}', document(apt=["--allow-unauthenticated"])):
            window.open_app_list(self.write(text))
            self.wait(lambda: "This file is not a CaramOS app backup" in self.labels(window.stack.get_visible_child()))
            window.open_app_list(self.write("{}"))   # the next one replaces the page
        window.open_app_list(str(self.files / "gone.caramos-apps"))
        self.wait(lambda: "The file could not be read" in self.labels(window.stack.get_visible_child()))
        self.assertEqual([], started)
        self.assertEqual([], self.simulated)   # nothing was even simulated
        self.assertFalse(window.jobs.busy)

    def test_the_page_is_checked_in_a_thread_and_shows_the_plan(self) -> None:
        window = self.window([entry("deb:firefox", Origin.PREINSTALLED, packages=("firefox",), name="Firefox")])
        gate = threading.Event()
        window.app_lists.backend = lambda: self.actions_module.Backend(
            simulate=lambda packages: gate.wait(5) and {}, flathub=lambda app_id: flathub_info(app_id, name="Krita"),
            apt_sizes=lambda names: {n: MB for n in names})
        window.open_app_list(self.write(document(catalog=["vlc"], flathub=["org.kde.krita"], apt=["git", "firefox"])))
        self.wait(lambda: "Checking the backup…" in self.labels(window.stack.get_visible_child()))   # the loading state
        self.assertEqual("applist", window.stack.get_visible_child_name())
        gate.set()
        self.wait(lambda: "Will be installed" in self.labels(window.stack.get_visible_child()))
        page = self.page(window)
        self.assertEqual(3, len(page.checks))
        self.assertIn("Firefox", self.labels(page))   # already there, by the name the scan gave it
        # The sizes arrive afterwards, in the background.
        self.wait(lambda: any(t.startswith("3 apps, about") for t in self.labels(page)))
        # The pages are Suggestions' but the work is Back up apps': the sidebar says so, and Cancel goes back there.
        self.assertEqual("suggest", window.section)
        self.assertIs(window.sidebar.rows["lists"], window.sidebar.listbox.get_selected_row())
        window.app_lists.back()
        self.assertEqual("lists", window.section)
        self.assertIs(window.sidebar.rows["lists"], window.sidebar.listbox.get_selected_row())

    def test_a_backup_of_this_computer_from_the_account_says_so(self) -> None:
        window = self.window([entry("deb:firefox", Origin.PREINSTALLED, packages=("firefox",), name="Firefox")])
        window.app_lists.backend = lambda: self.actions_module.Backend(
            simulate=lambda packages: {}, flathub=lambda app_id: None, apt_sizes=lambda names: {})
        window.app_lists.open_text(document(catalog=["vlc"]), this_computer=True)
        self.wait(lambda: "Will be installed" in self.labels(window.stack.get_visible_child()))
        self.assertIn("A backup of this computer, made on 2026-12-05.", self.labels(self.page(window)))

    def test_a_page_the_person_left_gets_no_answer(self) -> None:
        window = self.window([])
        gate = threading.Event()
        window.app_lists.backend = lambda: self.actions_module.Backend(
            simulate=lambda packages: gate.wait(5) and {}, flathub=lambda app_id: None, apt_sizes=lambda names: {})
        window.open_app_list(self.write(document(apt=["git"])))
        self.wait(lambda: "Checking the backup…" in self.labels(window.stack.get_visible_child()))
        window.app_lists.back()   # Back while it is still checking
        gate.set()
        for _ in range(100):
            self.GLib.MainContext.default().iteration(False)
        self.assertNotEqual("applist", window.stack.get_visible_child_name())

    def test_the_scan_is_awaited_when_it_has_not_finished(self) -> None:
        window = self.window()   # no scan result yet
        window.open_app_list(self.write(document(apt=["git"])))
        self.wait(lambda: self.scans != [])
        self.assertIn("Checking the backup…", self.labels(window.stack.get_visible_child()))
        window.inventory.inventory = self.inventory([])
        window.inventory.loading = False
        window._on_inventory()
        self.wait(lambda: "Will be installed" in self.labels(window.stack.get_visible_child()))

    def test_the_scan_failing_is_a_status_page(self) -> None:
        window = self.window()
        window.open_app_list(self.write(document(apt=["git"])))
        self.wait(lambda: self.scans != [])
        window.inventory.loading = False
        window.inventory.error = "the scan did not finish"
        window._on_inventory()
        self.wait(lambda: "The backup could not be checked" in self.labels(window.stack.get_visible_child()))

    def inventory(self, entries):
        from caramos_app_center import inventory as module

        inventory = module.parse_scan_output(Path(ROOT / "tests/data/inventory/cinnamon/scan.json").read_text(
            encoding="utf-8"))[0]
        return replace(inventory, entries=list(entries))

    def install(self, window, text, **kwargs):
        window.open_app_list(self.write(text))
        self.wait(lambda: "Will be installed" in self.labels(window.stack.get_visible_child()))

    def test_install_sends_one_batch_with_only_the_checked_rows(self) -> None:
        window = self.window([])
        started = []
        window._start_install = lambda apps, action, after, helper_action="", helper_args=None, groups=None: started.append(
            ([a.id for a in apps], action, helper_action, helper_args))
        self.install(window, document(catalog=["vlc"], flathub=["org.kde.krita"], apt=["git"]))
        page = self.page(window)
        page.checks[applist_flow.item_key("apt", "git")].set_active(False)
        next(b for b in self.buttons(page) if b.get_label() == "Install 2 apps").emit("clicked")
        self.assertEqual([(["vlc", "org.kde.krita"], "install", "batch", ["install=vlc", "flathub-install=org.kde.krita"])],
                         started)

    def test_nothing_installs_while_another_job_runs(self) -> None:
        window = self.window([])
        started = []
        window._start_install = lambda *args, **kwargs: started.append(args)
        self.install(window, document(catalog=["vlc"]))
        window.jobs.attach_external("Updating")
        toasts = self.toasts(window)
        next(b for b in self.buttons(self.page(window)) if b.get_label() == "Install 1 app").emit("clicked")
        self.assertEqual([], started)
        self.assertEqual(["Wait until the current job is done"], toasts)
        window.jobs.release_external()

    def test_apps_with_warnings_are_asked_first_and_a_declined_one_leaves_the_step(self) -> None:
        warned = [app_id for app_id, app in CATALOG.apps.items() if app.warning is not None][:2]
        self.assertEqual(2, len(warned), "the catalog needs two apps with a warning for this test")
        window = self.window([])
        started = []
        window._start_install = lambda apps, action, after, helper_action="", helper_args=None, groups=None: started.append(
            helper_args)
        answers = iter([False, True])
        asked = []

        def ask(parent, app, on_answer):
            asked.append(app.id)
            on_answer(next(answers))

        self.install(window, document(catalog=["vlc", *warned]))
        with patch.object(self.window_module, "ask_before_install", ask):
            next(b for b in self.buttons(self.page(window)) if b.get_label() == "Install 3 apps").emit("clicked")
        self.assertEqual(warned, asked)   # one after the other, only the apps that have a warning
        self.assertEqual([["install=vlc", f"install={warned[1]}"]], started)

    def test_declining_every_warning_installs_nothing(self) -> None:
        warned = [app_id for app_id, app in CATALOG.apps.items() if app.warning is not None][:1]
        window = self.window([])
        started = []
        window._start_install = lambda *args, **kwargs: started.append(args)
        self.install(window, document(catalog=warned))
        toasts = self.toasts(window)
        with patch.object(self.window_module, "ask_before_install", lambda parent, app, answer: answer(False)):
            next(b for b in self.buttons(self.page(window)) if b.get_label() == "Install 1 app").emit("clicked")
        self.assertEqual([], started)
        self.assertEqual("applist", window.stack.get_visible_child_name())
        self.assertEqual(["Nothing was chosen to install."], toasts)

    def test_the_progress_page_follows_the_batch_and_the_done_page_lists_the_failures(self) -> None:
        window = self.window([])
        self.install(window, document(catalog=["vlc"], flathub=["org.kde.krita"], apt=["git", "nginx"]))
        self.wait(lambda: "Krita" in self.labels(self.page(window)))   # Flathub's name arrived
        with patch.object(self.window_module.InstallView, "start", lambda view: None):
            next(b for b in self.buttons(self.page(window)) if b.get_label() == "Install 4 apps").emit("clicked")
        self.assertEqual("install", window.stack.get_visible_child_name())
        view = window.install_view
        self.assertEqual("batch", view.helper_action)
        self.assertEqual(["install=vlc", "flathub-install=org.kde.krita", "pkg-install=git", "pkg-install=nginx"],
                         view.args)
        self.assertEqual("Installing 4 apps", window.jobs.state.title)
        self.assertEqual(["vlc", "org.kde.krita", "git", "nginx"], list(view.rows))
        # What the helper reports for a batch: per-app events, and "packages" for the one apt-get run.
        for event in ({"event": "start", "id": "vlc", "index": 1, "total": 2},
                      {"event": "done", "id": "vlc", "ok": True},
                      {"event": "start", "id": "org.kde.krita", "index": 2, "total": 2},
                      {"event": "done", "id": "org.kde.krita", "ok": False, "error": "no space", "code": ""},
                      {"event": "start", "id": "packages", "index": 1, "total": 1},
                      {"event": "done", "id": "git", "ok": True},
                      {"event": "done", "id": "nginx", "ok": False, "error": "E: broken"},
                      {"event": "finished", "ok": False, "failed": ["org.kde.krita", "nginx"]}):
            view._on_event(event)
        self.assertTrue(view.rows["git"].spinner.get_spinning() or view.results["git"][0])
        loads = list(self.scans)
        view._on_exit(1, False)
        self.wait(lambda: window.stack.get_visible_child_name() == "done")
        done = window.stack.get_visible_child()
        self.assertIn("2 apps were not installed", self.labels(done))
        self.assertIn("2 other apps are installed.", " ".join(self.labels(done)))
        shown = self.labels(done)
        self.assertIn("Krita", shown)   # the failed rows by the names the page showed
        self.assertIn("nginx", shown)
        # A scan afterwards shows the computer as it is now.
        self.assertGreater(len(self.scans), len(loads))
        self.assertEqual({"ram": False, "updates": "local"}, self.scans[-1])
        # Try again installs what failed, again as one batch.
        retried = []
        window._start_install = lambda apps, action, after, helper_action="", helper_args=None, groups=None: retried.append(
            (helper_action, helper_args))
        next(b for b in self.buttons(done) if b.get_label() == "Try again").emit("clicked")
        self.assertEqual([("batch", ["flathub-install=org.kde.krita", "pkg-install=nginx"])], retried)

    def test_a_flathub_install_that_worked_scans_with_the_network_and_one_that_failed_does_not(self) -> None:
        for krita_ok, mode in ((True, "network"), (False, "local")):
            with self.subTest(krita_ok=krita_ok):
                window = self.window([])
                self.install(window, document(catalog=["vlc"], flathub=["org.kde.krita"], apt=["git"]))
                self.wait(lambda: "Krita" in self.labels(self.page(window)))
                with patch.object(self.window_module.InstallView, "start", lambda view: None):
                    next(b for b in self.buttons(self.page(window)) if b.get_label() == "Install 3 apps").emit(
                        "clicked")
                view = window.install_view
                for event in ({"event": "done", "id": "vlc", "ok": True},
                              {"event": "done", "id": "org.kde.krita", "ok": krita_ok, "error": "" if krita_ok else "x"},
                              {"event": "done", "id": "git", "ok": True}):
                    view._on_event(event)
                view._on_exit(0 if krita_ok else 1, False)
                self.wait(lambda: window.stack.get_visible_child_name() == "done")
                self.assertEqual({"ram": False, "updates": mode}, self.scans[-1])

    def test_cancelling_the_password_goes_back_to_the_list(self) -> None:
        window = self.window([])
        self.install(window, document(catalog=["vlc"]))
        with patch.object(self.window_module.InstallView, "start", lambda view: None):
            next(b for b in self.buttons(self.page(window)) if b.get_label() == "Install 1 app").emit("clicked")
        toasts = self.toasts(window)
        window.install_view._on_exit(126, True)
        self.assertEqual("applist", window.stack.get_visible_child_name())
        self.assertEqual(["Authentication was cancelled. Nothing was changed."], toasts)
        self.assertFalse(window.jobs.busy)

    def test_a_file_that_comes_early_or_during_an_install_waits(self) -> None:
        window = self.window([], app_list="/tmp/early.caramos-apps")
        self.assertEqual("/tmp/early.caramos-apps", window.pending_app_list)
        window.detected = False
        window.open_app_list("/tmp/second.caramos-apps")
        self.assertEqual("/tmp/second.caramos-apps", window.pending_app_list)
        # Once the installed apps are known, the waiting file opens.
        opened = []
        window.open_app_list = opened.append
        window._on_detected(set())
        self.assertEqual(["/tmp/second.caramos-apps"], opened)
        self.assertIsNone(window.pending_app_list)

    def test_export_writes_a_list_and_toasts(self) -> None:
        window = self.window([entry("catalog:onlyoffice", Origin.CATALOG, catalog_id="onlyoffice", user_installed=True),
                              entry("flatpak:org.kde.krita", Origin.FLATHUB, flatpak_id="org.kde.krita",
                                    user_installed=True)])
        toasts = self.toasts(window)
        target = self.files / "saved.caramos-apps"
        with patch.object(self.actions_module.applist_page, "ask_save_path", lambda parent, name, on_path: on_path(
                str(target))):
            window.activate_action("win.export-list", None)
            self.wait(lambda: toasts)
        self.assertEqual(["Backed up 2 apps."], toasts)
        data = json.loads(target.read_text(encoding="utf-8"))
        self.assertEqual((["onlyoffice"], ["org.kde.krita"]), (data["catalog"], data["flathub"]))
        applist.parse_list(target.read_text(encoding="utf-8"))

    def test_export_write_error_is_a_toast(self) -> None:
        window = self.window([])
        toasts = self.toasts(window)
        with patch.object(self.actions_module.applist_page, "ask_save_path", lambda parent, name, on_path: on_path(
                str(self.files / "no" / "such" / "folder.caramos-apps"))):
            window.activate_action("win.export-list", None)
            self.wait(lambda: toasts)
        self.assertEqual(["The backup could not be saved."], toasts)

    def test_export_waits_for_the_first_scan(self) -> None:
        window = self.window()
        asked = []
        with patch.object(self.actions_module.applist_page, "ask_save_path",
                          lambda parent, name, on_path: asked.append(name)):
            window.activate_action("win.export-list", None)
            self.assertEqual([], asked)
            self.assertEqual(1, len(self.scans))   # it asked for a scan
            window.inventory.inventory = self.inventory([])
            window.inventory.loading = False
            window._on_inventory()
        self.assertEqual(1, len(asked))
        # Owner check 13/12: the name is in the language of the App Center (English here).
        self.assertRegex(asked[0], r"^app-backup-\d{4}-\d\d-\d\d\.caramos-apps$")

    def test_export_when_the_scan_fails_says_so(self) -> None:
        window = self.window()
        toasts = self.toasts(window)
        window.activate_action("win.export-list", None)
        window.inventory.loading = False
        window.inventory.error = "failed"
        window._on_inventory()
        self.assertEqual(["The App Center could not read the apps on this computer."], toasts)

    def test_choosing_a_file_opens_it(self) -> None:
        window = self.window([])
        opened = []
        window.open_app_list = opened.append
        with patch.object(self.actions_module.applist_page, "ask_open_path", lambda parent, on_path: on_path("/tmp/a")):
            window.activate_action("win.import-list", None)
        self.assertEqual(["/tmp/a"], opened)


if __name__ == "__main__":
    unittest.main()
