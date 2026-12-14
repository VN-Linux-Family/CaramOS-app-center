"""Installer files a person opens with the App Center (.deb, AppImage): reading them without running them
(local_files.py), the helper's verbs and its side of installing an AppImage (local_install.py), and how they show in
Installed and History."""

import io
import json
import os
import shutil
import struct
import subprocess
import tarfile
import tempfile
import unittest
from datetime import datetime
from pathlib import Path

from caramos_app_center import helper, helper_actions, history, local_files, local_install, rowmodel
from caramos_app_center.catalog import load_catalog
from caramos_app_center.model import Entry, Kind, Origin, Tab
from caramos_app_center.pkgdb import AptEvent

ROOT = Path(__file__).resolve().parents[1]
DATA = ROOT / "usr/share/caramos-app-center"
PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 64
SVG = b'<?xml version="1.0"?>\n<svg xmlns="http://www.w3.org/2000/svg"/>'
DESKTOP = b"""[Desktop Entry]
Type=Application
Name=Test App
Name[vi]=App Thu
Comment=Tests things
Exec=AppRun --no-sandbox %U ; rm -rf /
Icon=testapp
Categories=Utility;Bad Category;Development;
StartupWMClass=testapp
X-AppImage-Version=2.1.0
"""


def build_deb(folder: Path, *, package="testapp", version="1.2.3", arch="amd64", postinst=b"", cron=False,
              desktop=True) -> Path:
    tree = folder / "tree"
    (tree / "DEBIAN").mkdir(parents=True)
    (tree / "DEBIAN/control").write_text(
        f"Package: {package}\nVersion: {version}\nArchitecture: {arch}\nMaintainer: Test Maker <maker@example.com>\n"
        f"Installed-Size: 2048\nHomepage: https://example.com/testapp\nDescription: A test app\n Longer text.\n .\n"
        f" Second paragraph.\n", encoding="utf-8")
    if postinst:
        (tree / "DEBIAN/postinst").write_bytes(postinst)
        os.chmod(tree / "DEBIAN/postinst", 0o755)
    if desktop:
        (tree / "usr/share/applications").mkdir(parents=True)
        (tree / "usr/share/applications/testapp.desktop").write_bytes(DESKTOP)
        (tree / "usr/share/icons/hicolor/48x48/apps").mkdir(parents=True)
        (tree / "usr/share/icons/hicolor/48x48/apps/testapp.png").write_bytes(PNG + b"small")
        (tree / "usr/share/icons/hicolor/256x256/apps").mkdir(parents=True)
        (tree / "usr/share/icons/hicolor/256x256/apps/testapp.png").write_bytes(PNG + b"big")
    if cron:
        (tree / "etc/cron.daily").mkdir(parents=True)
        (tree / "etc/cron.daily/testapp").write_text("#!/bin/sh\n", encoding="utf-8")
    path = folder / f"{package}_{version}_{arch}.deb"
    subprocess.run(["dpkg-deb", "--root-owner-group", "-Zgzip", "--build", str(tree), str(path)], check=True,
                   capture_output=True)
    return path


def elf_runtime(size: int = 4096, fuse2: bool = True) -> bytes:
    """An ELF header whose section headers end at `size` (as an AppImage runtime's do), with the type 2 mark."""

    head = bytearray(64)
    head[:4] = b"\x7fELF"
    head[4], head[5], head[6] = 2, 1, 1
    head[8:11] = b"AI\x02"
    struct.pack_into("<Q", head, 0x28, size - 64)
    struct.pack_into("<HH", head, 0x3A, 64, 1)
    body = bytes(head) + (b"libfuse.so.2\x00" if fuse2 else b"")
    return body + b"\x00" * (size - len(body))


def build_appimage(folder: Path, *, desktop: bytes = DESKTOP, electron=True, fuse2=True) -> Path:
    tree = folder / "squash"
    tree.mkdir()
    (tree / "testapp.desktop").write_bytes(desktop)
    (tree / "usr/share/icons/hicolor/256x256/apps").mkdir(parents=True)
    (tree / "usr/share/icons/hicolor/256x256/apps/testapp.png").write_bytes(PNG)
    os.symlink("usr/share/icons/hicolor/256x256/apps/testapp.png", tree / ".DirIcon")
    (tree / "AppRun").write_text("#!/bin/sh\n", encoding="utf-8")
    if electron:
        (tree / "chrome-sandbox").write_bytes(b"\x7fELF")
    (tree / "payload").write_bytes(os.urandom(1200 * 1024))   # an AppImage is at least 1 MiB
    image = folder / "image.squashfs"
    subprocess.run(["mksquashfs", str(tree), str(image), "-quiet", "-noappend", "-all-root", "-no-progress"],
                   check=True, capture_output=True)
    path = folder / "Test_App-2.1.0-x86_64.AppImage"
    path.write_bytes(elf_runtime(fuse2=fuse2) + image.read_bytes())
    return path


HAS_DPKG = shutil.which("dpkg-deb") is not None
HAS_SQUASHFS = shutil.which("mksquashfs") is not None and shutil.which("unsquashfs") is not None


class ReadingTests(unittest.TestCase):
    def test_kind_by_the_first_bytes(self):
        with tempfile.TemporaryDirectory() as tmp:
            cases = {"a.deb": (b"!<arch>\ndebian-binary   ", "deb"), "b.AppImage": (b"\x7fELF\x02\x01\x01\x00AI\x02", "appimage"),
                     "c.deb": (b"<html>", ""), "d.AppImage": (b"\x7fELF\x02\x01\x01\x00\x00\x00", "")}
            for name, (data, kind) in cases.items():
                (Path(tmp) / name).write_bytes(data)
                self.assertEqual(kind, local_files.kind_of(Path(tmp) / name), name)
            self.assertEqual("", local_files.kind_of(Path(tmp) / "missing.deb"))

    def test_control_fields_and_description(self):
        fields = local_files.parse_control("Package: x\nDescription: Short one\n Line one\n .\n Line two\n")
        self.assertEqual("Short one\nLine one\n\nLine two", fields["Description"])
        self.assertEqual(("Short one", "Line one\n\nLine two"), local_files._description(fields["Description"]))
        self.assertEqual(("Desktop App", ""), local_files._description("Desktop App\n(none)"))

    def test_desktop_files_are_cleaned(self):
        info = local_files.parse_desktop(DESKTOP)
        self.assertEqual(("Test App", "App Thu", "testapp", "2.1.0"), (info.name, info.name_vi, info.icon, info.version))
        # Only field codes and plain options of Exec are kept; the shell words after them are not.
        self.assertEqual(("--no-sandbox", "%U"), info.exec_args)
        self.assertEqual(("Utility", "Development"), info.categories)
        bad = local_files.parse_desktop(b"[Desktop Entry]\nName=Evil;Name\nComment=ok\\nX\nIcon=../../x y\n")
        self.assertEqual(("", ""), (bad.name, bad.icon))
        self.assertEqual("", local_files.parse_desktop(b"not a desktop file").name)

    def test_names_versions_and_maker(self):
        self.assertEqual("1.0.238", local_files.version_from_file_name("tabby-1.0.238-linux-x64.AppImage"))
        self.assertEqual("3.5.452", local_files.version_from_file_name(
            "desktop-3.5.452-build-261201b6psn2xzb-x86_64.AppImage"))
        self.assertEqual("", local_files.version_from_file_name("Hoppscotch_linux_x64.deb"))
        self.assertEqual("3.5.452", local_files._appimage_version("261201b6psn2xzb", "desktop-3.5.452-x86_64.AppImage"))
        self.assertEqual("Google Inc.", local_files.display_name_of("Google Inc. <linux@google.com>"))
        self.assertEqual("cong-cu-viet", local_files.slug_of("", "Công cụ Việt!"))
        self.assertEqual("drawio", local_files.name_key("Draw.IO"))

    def test_icon_choice(self):
        icons = ["usr/share/icons/hicolor/48x48/apps/app.png", "usr/share/icons/hicolor/256x256/apps/app.png",
                 "usr/share/icons/hicolor/1024x1024/apps/app.png", "usr/share/icons/hicolor/256x256/apps/other.png"]
        self.assertEqual(icons[1], local_files.pick_icon("app", icons))
        self.assertEqual("", local_files.pick_icon("", icons))
        self.assertEqual(("png", "svg", ""), (local_files.icon_kind(PNG), local_files.icon_kind(SVG),
                                             local_files.icon_kind(b"GIF89a")))

    def test_links_inside_the_image(self):
        entries = {".DirIcon": ("l", "usr/share/a.png"), "usr/share/a.png": ("l", "../share/icons/a.png"),
                   "usr/share/icons/a.png": ("-", ""), "abs": ("l", "/usr/share/icons/a.png"),
                   "out": ("l", "../../../etc/passwd"), "loop": ("l", "loop")}
        self.assertEqual("usr/share/icons/a.png", local_files.resolve(entries, ".DirIcon"))
        self.assertEqual("usr/share/icons/a.png", local_files.resolve(entries, "abs"))
        self.assertEqual("", local_files.resolve(entries, "out"))   # etc/passwd is not in the image
        self.assertEqual("", local_files.resolve(entries, "loop"))

    def test_listing(self):
        text = ("drwxr-xr-x root/root  567 2026-10-07 04:58 squashfs-root\n"
                "lrwxrwxrwx root/root   46 2026-10-07 04:58 squashfs-root/.DirIcon -> usr/a b.png\n"
                "-rw-r--r-- root/root  259 2026-10-07 04:58 squashfs-root/my app.desktop\n")
        self.assertEqual({".DirIcon": ("l", "usr/a b.png"), "my app.desktop": ("-", "")},
                         local_files.parse_listing(text))


@unittest.skipUnless(HAS_DPKG, "needs dpkg-deb")
class DebTests(unittest.TestCase):
    def test_reads_a_deb(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = build_deb(Path(tmp))
            deb = local_files.read_deb(path)
        self.assertEqual(("testapp", "1.2.3", "amd64", "Test Maker"), (deb.package, deb.version, deb.architecture,
                                                                      deb.maker))
        self.assertEqual(("A test app", "Longer text.\n\nSecond paragraph."), (deb.summary, deb.description))
        self.assertEqual(("Test App", "Tests things", ("testapp.desktop",)), (deb.title, deb.comment, deb.launchers))
        self.assertEqual(PNG + b"big", deb.icon_data)
        self.assertEqual(("https://example.com/testapp", 2048, False), (deb.homepage, deb.installed_kb,
                                                                         deb.adds_source))

    def test_a_deb_that_adds_its_own_software_source(self):
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / "a").mkdir()
            (Path(tmp) / "b").mkdir()
            by_script = build_deb(Path(tmp) / "a",
                                  postinst=b"#!/bin/sh\necho deb https://x > /etc/apt/sources.list.d/x.list\n")
            by_cron = build_deb(Path(tmp) / "b", cron=True)
            self.assertTrue(local_files.read_deb(by_script).adds_source)
            self.assertTrue(local_files.read_deb(by_cron).adds_source)

    def test_broken_files(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = build_deb(Path(tmp))
            whole = path.read_bytes()
            self.assertTrue(local_files.ar_complete(str(path)))
            # Cut short at its start, and cut short after its control fields (dpkg-deb --field still reads those).
            for length in (200, len(whole) - 64):
                cut = Path(tmp) / f"cut-{length}.deb"
                cut.write_bytes(whole[:length])
                with self.assertRaises(local_files.FileError) as caught:
                    local_files.read_deb(cut)
                self.assertEqual("broken", caught.exception.kind, length)
            with self.assertRaises(local_files.FileError) as caught:
                local_files.read_deb(Path(tmp) / "gone.deb")
            self.assertEqual("missing", caught.exception.kind)


class PlanTests(unittest.TestCase):
    DEB = local_files.DebFile(path="/home/a/Tải về/x.deb", file_name="x.deb", size=1, sha256="0" * 64,
                              package="testapp", version="2.0", architecture="amd64")

    def run_fake(self, installed="", arches=b"amd64\n", older=True):
        def run(args):
            if args[:2] == ["dpkg-query", "--show"]:
                return (0, f"installed\t{installed}".encode()) if installed else (1, b"")
            if args[:2] == ["dpkg", "--print-architecture"]:
                return 0, arches
            if args[:2] == ["dpkg", "--print-foreign-architectures"]:
                return 0, b"i386\n"
            if args[:2] == ["dpkg", "--compare-versions"]:
                return (0 if older else 1), b""
            raise AssertionError(args)
        return run

    def test_relations(self):
        sim = lambda args: (0, b"Inst libfoo1 (1 Ubuntu)\nInst testapp (2.0 local-deb)\n")  # noqa: E731
        plan = local_files.plan_deb(self.DEB, self.run_fake(), sim)
        self.assertEqual(("new", ("libfoo1",), ""), (plan.relation, plan.extra, plan.problem))
        self.assertEqual("same", local_files.plan_deb(self.DEB, self.run_fake("2.0"), sim).relation)
        self.assertEqual("upgrade", local_files.plan_deb(self.DEB, self.run_fake("1.0", older=False), sim).relation)
        self.assertEqual("downgrade", local_files.plan_deb(self.DEB, self.run_fake("3.0", older=True), sim).relation)

    def test_simulation_names_the_choice_and_the_file(self):
        seen = []
        local_files.plan_deb(self.DEB, self.run_fake("3.0"), lambda args: seen.append(args) or (0, b""))
        self.assertEqual(["--allow-downgrades", "--", "/home/a/Tải về/x.deb"], seen[0][-3:])
        self.assertIn("-s", seen[0])
        self.assertIn("--no-remove", seen[0])
        self.assertEqual(["--reinstall"], local_files.install_flags("same"))

    def test_problems(self):
        arm = local_files.plan_deb(self.DEB, self.run_fake(arches=b"arm64\n"), lambda args: (0, b""))
        self.assertEqual("architecture", arm.problem)
        unmet = local_files.plan_deb(self.DEB, self.run_fake(), lambda args: (100, b"E: Unmet dependencies"))
        self.assertEqual(("unmet", "E: Unmet dependencies"), (unmet.problem, unmet.details))
        remove = local_files.plan_deb(self.DEB, self.run_fake(), lambda args: (0, b"Remv other [1]\n"))
        self.assertEqual("would-remove", remove.problem)


@unittest.skipUnless(HAS_SQUASHFS, "needs squashfs-tools")
class AppImageTests(unittest.TestCase):
    def test_reads_an_appimage_without_running_it(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = build_appimage(Path(tmp))
            path.chmod(0o644)   # nothing runs it: it need not be executable
            image = local_files.read_appimage(path)
            self.assertEqual(local_files.sha256_of(path), image.sha256)
        self.assertEqual(("Test App", "2.1.0", "testapp", "file-testapp"), (image.name, image.version,
                                                                            image.desktop_id, image.file_id))
        self.assertEqual((PNG, "png"), (image.icon_data, image.icon_type))
        self.assertEqual((True, True, "testapp"), (image.electron, image.needs_fuse2, image.wm_class))
        self.assertEqual(["--no-sandbox"], local_files.run_arguments(image))

    def test_newer_runtime_without_fuse2_and_no_desktop_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            image = local_files.read_appimage(build_appimage(Path(tmp), desktop=b"junk", electron=False, fuse2=False))
        self.assertEqual(("Test", "2.1.0", False, False), (image.name, image.version, image.electron,
                                                           image.needs_fuse2))
        self.assertEqual(["--no-sandbox"], local_files.run_arguments(
            local_files.AppImageFile(path="", file_name="", size=0, sha256="", offset=0, name="", electron=True)))

    def test_not_an_appimage(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "x.AppImage"
            path.write_bytes(elf_runtime() + b"\x00" * (1100 * 1024))
            with self.assertRaises(local_files.FileError):
                local_files.read_appimage(path)


class TwinTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.catalog = load_catalog(DATA / "catalog.json", recipe_dir=None)

    def test_no_catalog_id_looks_like_an_installed_file(self):
        self.assertFalse([app_id for app_id in self.catalog.apps if app_id.startswith(local_files.FILE_ID_PREFIX)])

    def test_the_catalog_version_of_the_same_app(self):
        def deb(package, name=""):
            return local_files.DebFile(path="/x.deb", file_name="x.deb", size=1, sha256="", package=package,
                                       version="1", architecture="amd64", name=name)

        self.assertEqual("hoppscotch", local_files.deb_twin(self.catalog, deb("hoppscotch")).id)
        self.assertEqual("drawio", local_files.deb_twin(self.catalog, deb("draw.io", "drawio")).id)
        self.assertEqual("google-chrome", local_files.deb_twin(self.catalog, deb("google-chrome-stable")).id)
        self.assertIsNone(local_files.deb_twin(self.catalog, deb("testapp-nobody-has", "Test App")))
        image = local_files.AppImageFile(path="/x", file_name="tabby-1.0.238-linux-x64.AppImage", size=1, sha256="",
                                         offset=0, name="Tabby", desktop_id="tabby")
        self.assertEqual("tabby", local_files.appimage_twin(self.catalog, image).id)


class HelperRequestTests(unittest.TestCase):
    SHA = "a" * 64

    def test_file_verbs(self):
        for argv in (["deb-install", "/home/a/Tải về/x.deb", self.SHA, "new"],
                     ["deb-install", "/home/a/x.deb", self.SHA, "downgrade"],
                     ["appimage-install", "/home/a/X.AppImage", self.SHA, "file-x"],
                     ["appimage-remove", "file-tabby"]):
            self.assertEqual(argv[0], helper_actions.parse_request(argv).action)

    def test_refused_file_requests(self):
        for argv in (["deb-install", "x.deb", self.SHA, "new"], ["deb-install", "/home/a/../b/x.deb", self.SHA, "new"],
                     ["deb-install", "/home/a//x.deb", self.SHA, "new"], ["deb-install", "/a\nb.deb", self.SHA, "new"],
                     ["deb-install", "/home/a/x.deb", "A" * 64, "new"], ["deb-install", "/home/a/x.deb", self.SHA, "x"],
                     ["deb-install", "/home/a/x.deb", self.SHA], ["appimage-install", "/a/x", self.SHA, "tabby"],
                     ["appimage-install", "/a/x", self.SHA, "file-../x"], ["appimage-remove", "tabby"],
                     ["appimage-remove", "file-a", "file-b"]):
            with self.assertRaises(helper.UsageError, msg=argv):
                helper_actions.parse_request(argv)


class TakeCopyTests(unittest.TestCase):
    def test_copy_only_with_the_sha256_shown(self):
        with tempfile.TemporaryDirectory() as tmp:
            source = Path(tmp) / "x.deb"
            source.write_bytes(b"hello")
            work = Path(tmp) / "work"
            sha = local_files.sha256_of(source)
            copy = local_install.take_copy(str(source), sha, ".deb", work)
            self.assertEqual((b"hello", f"{sha}.deb", 0o644), (copy.read_bytes(), copy.name, copy.stat().st_mode & 0o777))
            with self.assertRaises(local_install.FileInstallError) as caught:
                local_install.take_copy(str(source), "b" * 64, ".deb", work)
            self.assertEqual("changed", caught.exception.code)
            self.assertEqual([], list(work.iterdir()))
            link = Path(tmp) / "link.deb"
            link.symlink_to(source)
            with self.assertRaises(local_install.FileInstallError) as caught:
                local_install.take_copy(str(link), sha, ".deb", work)
            self.assertEqual("file-unreadable", caught.exception.code)


class InstallAppImageTests(unittest.TestCase):
    IMAGE = local_files.AppImageFile(path="/home/a/Test.AppImage", file_name="Test.AppImage", size=10, sha256="",
                                     offset=0, name="Test App", version="2.1.0", comment="Tests things",
                                     desktop_id="testapp", icon_data=PNG, icon_type="png",
                                     exec_args=("--no-sandbox", "%U"), categories=("Utility",), wm_class="testapp",
                                     electron=True)

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.place = local_install.Placement("file-testapp", self.root)
        self.lines = []

    def tearDown(self):
        self.tmp.cleanup()

    def install(self, image=None):
        copy = self.root / "copy.AppImage"
        copy.write_bytes(b"\x7fELF image")
        local_install.install_appimage(copy, image or self.IMAGE, self.place, sha256="c" * 64, run=lambda args: 0,
                                       say=self.lines.append, now=lambda: 0)

    def test_install_writes_the_app_its_menu_entry_and_state(self):
        self.install()
        image = self.root / "opt/caramos-apps/file-testapp/testapp.AppImage"
        self.assertEqual((b"\x7fELF image", 0o755), (image.read_bytes(), image.stat().st_mode & 0o777))
        self.assertEqual(PNG, (self.root / "opt/caramos-apps/file-testapp/icon.png").read_bytes())
        launcher = (self.root / "usr/share/applications/caramos-file-testapp.desktop").read_text(encoding="utf-8")
        self.assertIn("Exec=/opt/caramos-apps/file-testapp/testapp.AppImage --no-sandbox %U\n", launcher)
        self.assertIn("Icon=/opt/caramos-apps/file-testapp/icon.png\n", launcher)
        self.assertIn("X-CaramOS-App-Center=file-testapp\n", launcher)
        self.assertIn("StartupWMClass=testapp\n", launcher)
        profile = (self.root / "etc/apparmor.d/caramos-file-testapp").read_text(encoding="utf-8")
        self.assertIn("profile caramos-file-testapp /opt/caramos-apps/file-testapp/testapp.AppImage", profile)
        state = local_install.read_state(self.place)
        self.assertEqual(("Test App", "2.1.0", "c" * 64), (state["name"], state["version"], state["sha256"]))
        self.assertEqual({"file-testapp"}, set(local_install.installed_files(self.root)))

    def test_a_newer_file_takes_the_place_of_the_old_one(self):
        self.install()
        from dataclasses import replace

        self.install(replace(self.IMAGE, version="2.2.0", electron=False, icon_data=b"", icon_type=""))
        self.assertEqual("2.2.0", local_install.read_state(self.place)["version"])
        self.assertFalse((self.root / "etc/apparmor.d/caramos-file-testapp").exists())
        self.assertFalse((self.root / "opt/caramos-apps/file-testapp/icon.png").exists())
        launcher = (self.root / "usr/share/applications/caramos-file-testapp.desktop").read_text(encoding="utf-8")
        self.assertIn("Icon=application-x-executable\n", launcher)

    def test_never_over_what_it_did_not_install(self):
        (self.root / "opt/caramos-apps/file-testapp").mkdir(parents=True)
        with self.assertRaises(local_install.FileInstallError) as caught:
            self.install()
        self.assertEqual("not-ours", caught.exception.code)

    def test_remove_takes_what_it_wrote(self):
        self.install()
        (self.root / "opt/caramos-apps/other").mkdir()
        local_install.remove_appimage(self.place, run=lambda args: 0, say=self.lines.append)
        self.assertFalse((self.root / "opt/caramos-apps/file-testapp").exists())
        self.assertFalse((self.root / "usr/share/applications/caramos-file-testapp.desktop").exists())
        self.assertFalse((self.root / "etc/apparmor.d/caramos-file-testapp").exists())
        self.assertFalse((self.root / "var/lib/caramos-app-center/files/file-testapp.json").exists())
        self.assertTrue((self.root / "opt/caramos-apps/other").is_dir())
        with self.assertRaises(local_install.FileInstallError):
            local_install.remove_appimage(self.place, run=lambda args: 0, say=self.lines.append)


class InstalledAndHistoryTests(unittest.TestCase):
    def entry(self, **fields):
        values = dict(id="appimage:/opt/caramos-apps/file-tabby/tabby.AppImage", name="Tabby", kind=Kind.APP,
                      tab=Tab.YOURS, section="windows", origin=Origin.APPIMAGE,
                      appimage="/opt/caramos-apps/file-tabby/tabby.AppImage")
        values.update(fields)
        return Entry(**values)

    def test_an_installed_appimage_file_is_removed_by_the_helper(self):
        entry = self.entry()
        self.assertEqual("file-tabby", rowmodel.file_appimage_id(entry))
        self.assertIn("remove", rowmodel.possible_actions(entry, home="/home/a"))
        self.assertEqual([("appimage-remove", ["file-tabby"])],
                         rowmodel.entry_steps(entry, "remove", apt_updates={}, plan=None))
        for path in ("/opt/caramos-apps/tabby/Tabby.AppImage", "/opt/caramos-apps/file-tabby/other.AppImage",
                     "/opt/caramos-apps/file-tabby/x/tabby.AppImage"):
            other = self.entry(appimage=path)
            self.assertEqual("", rowmodel.file_appimage_id(other), path)
            self.assertNotIn("remove", rowmodel.possible_actions(other, home="/home/a"), path)
        self.assertEqual("", rowmodel.file_appimage_id(self.entry(catalog_id="tabby")))

    def test_where_a_deb_file_came_from(self):
        entry = self.entry(id="deb:testapp", appimage="", packages=("testapp",), origin=Origin.FILE,
                           installed_on="2026-12-14")
        self.assertIn(".deb", rowmodel._source(entry))
        self.assertIn("14/12/2026", rowmodel._source(entry))

    def test_history_names_installed_files(self):
        now = datetime(2026, 12, 14, 18, 0)
        records = [{"time": "2026-12-14T09:00:00", "action": "deb-install", "items": ["testapp"], "ok": True,
                    "name": "Test App"},
                   {"time": "2026-12-14T10:00:00", "action": "appimage-install", "items": ["file-tabby"], "ok": True,
                    "name": "Tabby"},
                   {"time": "2026-12-14T11:00:00", "action": "appimage-remove", "items": ["file-tabby"], "ok": True,
                    "name": "Tabby"},
                   {"time": "2026-12-14T11:30:00", "action": "deb-install", "items": ["broken"], "ok": False,
                    "name": "Broken"}]
        apt = [AptEvent(datetime(2026, 12, 14, 9, 0), "apt-get install", "", (("testapp", "1", False),), (), ()),
               AptEvent(datetime(2026, 12, 14, 12, 0), "apt-get remove", "", (), (), ("testapp",))]
        days = history.change_days([], [], apt, [], records, now, archive=lambda: {})
        self.assertEqual([("remove", "Test App"), ("remove", "Tabby"), ("install", "Tabby"), ("install", "Test App")],
                         [(change.kind, change.name) for change in days[0].changes])

    def test_history_gives_a_catalog_app_installed_from_its_file_its_catalog_name(self):
        from test_history import CatalogApp

        now = datetime(2026, 12, 14, 18, 0)
        catalog = [CatalogApp("hoppscotch", "Hoppscotch", "recipe", ["hoppscotch"], {"deb": "hoppscotch"})]
        records = [{"time": "2026-12-14T09:00:00", "action": "deb-install", "items": ["hoppscotch"], "ok": True,
                    "name": "hoppscotch"}]
        apt = [AptEvent(datetime(2026, 12, 14, 9, 0), "apt-get install", "", (("hoppscotch", "1", False),), (), ())]
        days = history.change_days([], catalog, apt, [], records, now, archive=lambda: {})
        self.assertEqual([("install", "Hoppscotch", "hoppscotch")],
                         [(change.kind, change.name, change.catalog_id) for change in days[0].changes])


class LauncherTests(unittest.TestCase):
    def test_deb_and_appimage_files_open_the_app_center(self):
        desktop = (ROOT / "usr/share/applications/caramos-app-center-file.desktop").read_text(encoding="utf-8")
        lines = desktop.splitlines()
        self.assertIn("Exec=/usr/bin/caramos-app-center --package-file %f", lines)
        self.assertIn("NoDisplay=true", lines)
        types = next(line for line in lines if line.startswith("MimeType=")).removeprefix("MimeType=").split(";")
        for mime in ("application/vnd.debian.binary-package", "application/x-deb", "application/vnd.appimage",
                     "application/x-iso9660-appimage"):
            self.assertIn(mime, types)
        install = (ROOT / "debian/install").read_text(encoding="utf-8")
        self.assertIn("usr/share/applications/caramos-app-center-file.desktop usr/share/applications/", install)
        control = (ROOT / "debian/control").read_text(encoding="utf-8")
        self.assertIn("squashfs-tools", control)   # unsquashfs reads an AppImage without running it

    def test_command_line(self):
        from caramos_app_center.ui.app import parse_args

        self.assertEqual("/home/a/x.deb", parse_args(["--package-file", "/home/a/x.deb"]).package_file)


if __name__ == "__main__":
    unittest.main()
