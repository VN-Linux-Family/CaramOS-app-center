"""Waydroid (ticket H-1163): the catalog entry, the recipe that installs it from Waydroid's own repository with Android's
images, and the launcher that shows Android in a Weston window on the X11 desktop."""

from __future__ import annotations

import contextlib
import importlib.machinery
import importlib.util
import io
import json
import os
import shutil
import struct
import subprocess
import tempfile
import time
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).parents[1]
DATA = ROOT / "usr/share/caramos-app-center"
RECIPE = DATA / "recipes/waydroid"
LAUNCHER = ROOT / "usr/lib/caramos-app-center/waydroid/caramos-waydroid"
# The images the fake server offers and the fake downloads are zipped with this time, so their checksums match on
# every call. With the clock's time, two installs on each side of a 2-second step made different zips, and the
# second install downloaded the images again (a CI failure on 15/12).
ZIP_TIME = (2026, 9, 27, 0, 0, 0)
_loader = importlib.machinery.SourceFileLoader("waydroid_recipe", str(RECIPE))
recipe = importlib.util.module_from_spec(importlib.util.spec_from_loader(_loader.name, _loader))
_loader.exec_module(recipe)

# https://repo.waydro.id/waydroid.gpg on 2026-12-15: it signs https://repo.waydro.id/dists/noble/InRelease.
WAYDROID_KEY = (ROOT / "tests/data/waydroid.gpg").read_bytes()
OTHER_KEY_ASC = ROOT / "keys/caramos-app-center-release.asc"

SYSTEM = {"datetime": 1790539062, "filename": "lineage-20.0-20260927-VANILLA-waydroid_x86_64-system.zip",
          "id": "053552725bf4ae25e2d3f7e6f1947203294aa9d73dc17fe1f3abe646e5d3bd8a", "size": 847449341,
          "url": "https://sourceforge.net/projects/waydroid/files/images/system/lineage/waydroid_x86_64/"
                 "lineage-20.0-20260927-VANILLA-waydroid_x86_64-system.zip/download", "version": "20.0"}
OLDER = dict(SYSTEM, datetime=1775215493, filename="lineage-20.0-20260403-VANILLA-waydroid_x86_64-system.zip")


def release(codename: str):
    """A computer of this Ubuntu release."""

    return patch.object(recipe.platform, "freedesktop_os_release", lambda: {"UBUNTU_CODENAME": codename})


def entry() -> dict:
    data = json.loads((DATA / "catalog.json").read_text(encoding="utf-8"))
    return next(app for app in data["apps"] if app["id"] == "waydroid")


class CatalogTests(unittest.TestCase):
    def test_entry_installs_from_waydroids_repository_and_warns_first(self) -> None:
        app = entry()
        self.assertEqual({"recipe": "waydroid"}, app["install"])
        self.assertEqual({"deb": "caramos-waydroid"}, app["detect"])
        self.assertEqual("vendor-apt", app["source"])
        self.assertNotIn("flathub", app)  # Waydroid is not on Flathub
        for lang in ("vi", "en"):
            self.assertEqual(4, len(app["warning"]["points"][lang]))
            self.assertIn("~/.local/share/waydroid", app["remove_note"][lang])
            self.assertIn("4 GB", app["warning"]["points"][lang][1])
            self.assertIn("ARM", app["warning"]["points"][lang][0])
            self.assertIn("F-Droid", app["warning"]["points"][lang][2])
        self.assertIn("Google Play", " ".join(app["cons"]["vi"]))
        self.assertIn("giả lập android", app["keywords"]["vi"])

    def test_icon_is_waydroids_own_128_px_png(self) -> None:
        icon = DATA / "icons" / entry()["icon"]
        header = icon.read_bytes()[:24]
        self.assertEqual(b"\x89PNG\r\n\x1a\n", header[:8])
        self.assertEqual((128, 128), struct.unpack(">II", header[16:24]))
        self.assertIn("waydroid.png is the\n icon of Waydroid's own waydroid package",
                      (ROOT / "debian/copyright").read_text(encoding="utf-8"))

    def test_launcher_is_shipped_and_named_by_the_menu_entry(self) -> None:
        self.assertTrue(os.access(LAUNCHER, os.X_OK))
        self.assertTrue(os.access(RECIPE, os.X_OK))
        self.assertEqual(str(LAUNCHER.relative_to(ROOT)), recipe.LAUNCHER.lstrip("/"))
        self.assertIn(f"Exec={recipe.LAUNCHER} open\n", recipe.DESKTOP_ENTRY)
        self.assertIn(f'SELF="{recipe.LAUNCHER}"', LAUNCHER.read_text(encoding="utf-8"))
        self.assertIn(f'ICON="{recipe.ICON}"', LAUNCHER.read_text(encoding="utf-8"))
        self.assertTrue((ROOT / recipe.ICON.lstrip("/")).is_file())
        self.assertIn("usr/share/caramos-app-center/recipes/waydroid", (ROOT / "Makefile").read_text(encoding="utf-8"))


@unittest.skipUnless(shutil.which("gpg"), "needs gpg")
class KeyTests(unittest.TestCase):
    def test_accepts_waydroids_key(self) -> None:
        recipe.check_key(WAYDROID_KEY)
        self.assertEqual(["7CE0331F71E0A238BB1002D70E406D181DCEE19C"], recipe.primary_fingerprints(WAYDROID_KEY))

    def test_rejects_another_key_or_one_more(self) -> None:
        with tempfile.TemporaryDirectory() as home:
            other = subprocess.run(["gpg", "--homedir", home, "--batch", "--dearmor"], input=OTHER_KEY_ASC.read_bytes(),
                                   capture_output=True, check=True).stdout
        with self.assertRaisesRegex(RuntimeError, "not the expected one"):
            recipe.check_key(other)
        with self.assertRaisesRegex(RuntimeError, "not the expected one"):
            recipe.check_key(WAYDROID_KEY + other)

    def test_rejects_an_armored_key_or_a_web_page(self) -> None:
        for data in (OTHER_KEY_ASC.read_bytes(), b"<html>Moved</html>", b""):
            with self.assertRaisesRegex(RuntimeError, "not a binary public key"):
                recipe.check_key(data)


class SourceTests(unittest.TestCase):
    def test_the_repository_trusts_only_waydroids_key(self) -> None:
        for codename in ("noble", "resolute"):
            with self.subTest(codename), release(codename):
                self.assertEqual("deb [arch=amd64 signed-by=/etc/apt/keyrings/waydroid.gpg] https://repo.waydro.id/ "
                                 f"{codename} main\n", recipe.source_line())
        for codename in ("", "plucky"):
            with self.subTest(codename), release(codename), self.assertRaisesRegex(RuntimeError, "version of CaramOS"):
                recipe.source_line()
        # The file name of Waydroid's own install script, so a manual install is replaced.
        self.assertEqual(Path("/etc/apt/sources.list.d/waydroid.list"), recipe.SOURCE)

    def test_images_are_vanilla_lineage_for_x86_64(self) -> None:
        self.assertEqual("https://ota.waydro.id/system/lineage/waydroid_x86_64/VANILLA.json", recipe.SYSTEM_OTA)
        self.assertEqual("https://ota.waydro.id/vendor/waydroid_x86_64/MAINLINE.json", recipe.VENDOR_OTA)
        # A folder Waydroid takes images from without downloading them itself.
        self.assertEqual(Path("/usr/share/waydroid-extra/images"), recipe.IMAGES)


class ImageListTests(unittest.TestCase):
    def newest(self, *images: dict) -> dict:
        body = json.dumps({"response": list(images)}).encode()
        with patch.object(recipe, "fetch", return_value=body):
            return recipe.newest_image(recipe.SYSTEM_OTA)

    def test_takes_the_newest_with_its_sha256(self) -> None:
        image = self.newest(OLDER, SYSTEM)
        self.assertEqual((SYSTEM["url"], SYSTEM["id"], SYSTEM["datetime"]), (image["url"], image["sha256"], image["datetime"]))

    def test_refuses_another_host_plain_http_or_no_sha256(self) -> None:
        for wrong in (dict(SYSTEM, url="https://example.com/system.zip"), dict(SYSTEM, url=SYSTEM["url"].replace("https", "http")),
                      dict(SYSTEM, id=""), dict(SYSTEM, filename="../x.zip")):
            with self.assertRaises(RuntimeError):
                self.newest(wrong)
        with self.assertRaisesRegex(RuntimeError, "lists no image"):
            self.newest()


class UnpackTests(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        patcher = patch.object(recipe, "IMAGES", self.root / "images")
        patcher.start()
        self.addCleanup(patcher.stop)

    def archive(self, **members: bytes) -> Path:
        path = self.root / "image.zip"
        with zipfile.ZipFile(path, "w") as zipped:
            for name, data in members.items():
                zipped.writestr(name, data)
        return path

    def test_takes_out_just_the_image(self) -> None:
        recipe.unpack(self.archive(**{"system.img": b"android"}), "system.img")
        self.assertEqual(b"android", (self.root / "images/system.img").read_bytes())
        self.assertEqual(["system.img"], os.listdir(self.root / "images"))

    def test_refuses_an_archive_with_anything_else(self) -> None:
        for members in ({"system.img": b"a", "../evil": b"b"}, {"vendor.img": b"a"}):
            with self.assertRaisesRegex(RuntimeError, "does not hold just system.img"):
                recipe.unpack(self.archive(**members), "system.img")
        self.assertFalse((self.root / "images/system.img").exists())


@unittest.skipUnless(shutil.which("dpkg-deb"), "dpkg-deb is needed")
class PackageTests(unittest.TestCase):
    def test_builds_caramos_waydroid_with_its_dependencies_menu_entries_and_diversions(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            deb = recipe.build_package(Path(folder))
            self.assertEqual(Path(folder) / "caramos-waydroid_1.0_all.deb", deb)
            fields = subprocess.run(["dpkg-deb", "-f", str(deb), "Package", "Architecture", "Depends"], check=True,
                                    capture_output=True, text=True).stdout
            self.assertIn("Package: caramos-waydroid\nArchitecture: all\n", fields)
            for dependency in ("waydroid", "weston", "x11-utils", "x11-xserver-utils", "xdotool", "libnotify-bin"):
                self.assertIn(dependency, fields)
            listing = subprocess.run(["dpkg-deb", "-c", str(deb)], check=True, capture_output=True, text=True).stdout
            self.assertIn("root/root", listing)
            self.assertIn("./usr/share/applications/caramos-waydroid.desktop", listing)
            self.assertIn("./usr/share/applications/caramos-waydroid-apk.desktop", listing)
            control = Path(folder) / "control"
            subprocess.run(["dpkg-deb", "-e", str(deb), str(control)], check=True)
            preinst = (control / "preinst").read_text(encoding="utf-8")
            postrm = (control / "postrm").read_text(encoding="utf-8")
            self.assertTrue(os.access(control / "preinst", os.X_OK))
            for path in ("/usr/share/applications/Waydroid.desktop", "/usr/share/applications/waydroid.app.install.desktop"):
                self.assertIn(f"dpkg-divert --package caramos-waydroid --rename --divert {path}.caramos-hidden --add {path}",
                              preinst)
                self.assertIn(f"dpkg-divert --package caramos-waydroid --rename --remove {path}", postrm)
        self.assertIn("MimeType=application/vnd.android.package-archive;\n", recipe.APK_ENTRY)
        self.assertIn(f"Exec={recipe.LAUNCHER} waydroid app install %f\n", recipe.APK_ENTRY)
        self.assertIn("NoDisplay=true\n", recipe.APK_ENTRY)
        self.assertIn("Comment[vi]=Chạy ứng dụng Android trong một cửa sổ (Waydroid)\n", recipe.DESKTOP_ENTRY)


class Run:
    """Fake subprocess.run: records the commands, fails the ones whose last word is in fail."""

    def __init__(self, fail: tuple[str, ...] = (), installed: tuple[str, ...] = ()) -> None:
        self.calls: list[list[str]] = []
        self.fail = fail
        self.installed = set(installed)

    def __call__(self, args, **_kwargs):
        args = [str(arg) for arg in args]
        self.calls.append(args)
        if args[0] == "dpkg-query":
            return type("Done", (), {"returncode": 0, "stdout": "installed" if args[-1] in self.installed else ""})()
        if args[0] == "apt-get" and "install" in args and not ({"update", *args} & set(self.fail)):
            self.installed |= {"caramos-waydroid", "waydroid", "libgbinder", "python3-gbinder"}
        if args[0] == "apt-get" and "purge" in args:
            self.installed -= set(args)
        code = 100 if args[-1] in self.fail or (args[0] in self.fail) else 0
        return type("Done", (), {"returncode": code, "stdout": "", "stderr": ""})()


class InstallTests(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.keyring = self.root / "keyrings/waydroid.gpg"
        self.source = self.root / "sources.list.d/waydroid.list"
        self.old_keyring = self.root / "share-keyrings/waydroid.gpg"
        self.images = self.root / "waydroid-extra/images"
        self.work = self.root / "var-lib-waydroid"
        self.state = self.root / "state/waydroid.json"
        (self.root / "var-tmp").mkdir()
        patcher = patch.multiple(recipe, KEYRING=self.keyring, SOURCE=self.source, OLD_KEYRING=self.old_keyring,
                                 IMAGES=self.images, WAYDROID_WORK=self.work, WAYDROID_CONFIG=self.work / "waydroid.cfg",
                                 STATE=self.state, WORK_PARENT=self.root / "var-tmp", DOWNLOADS=self.root / "dl",
                                 LOCALE_FILE=self.root / "no-locale")
        patcher.start()
        self.addCleanup(patcher.stop)
        self.downloads: list[str] = []

    def fetch(self, url: str, _limit: int) -> bytes:
        if url == recipe.KEY_URL:
            return WAYDROID_KEY
        kind = "system" if url == recipe.SYSTEM_OTA else "vendor"
        return json.dumps({"response": [dict(SYSTEM, filename=f"{kind}.zip", id=self.sums[kind])]}).encode()

    def download(self, image: dict, target: Path, _first: int, _last: int) -> None:
        self.downloads.append(image["filename"])
        kind = image["filename"].split(".")[0]
        with zipfile.ZipFile(target, "w") as zipped:
            zipped.writestr(zipfile.ZipInfo(f"{kind}.img", date_time=ZIP_TIME), self.content[kind])

    def run_main(self, action: str, run: Run, vm: bool = False) -> tuple[int, list[str]]:
        self.content = {"system": b"system-image", "vendor": b"vendor-image"}
        self.sums = {}
        for kind, data in self.content.items():
            path = self.root / f"{kind}.zip"
            with zipfile.ZipFile(path, "w") as zipped:
                zipped.writestr(zipfile.ZipInfo(f"{kind}.img", date_time=ZIP_TIME), data)
            self.sums[kind] = recipe.sha256(path)
        out = io.StringIO()
        with patch.object(recipe, "fetch", side_effect=self.fetch), \
                patch.object(recipe, "check_key", side_effect=lambda key: None), \
                patch.object(recipe, "check_computer"), patch.object(recipe, "in_virtual_machine", return_value=vm), \
                patch.object(recipe, "download", side_effect=self.download), \
                patch.object(recipe, "build_package", side_effect=lambda folder: folder / "caramos-waydroid_1.0_all.deb"), \
                patch.object(recipe.subprocess, "run", side_effect=run), contextlib.redirect_stdout(out):
            code = recipe.main(["waydroid", action])
        return code, out.getvalue().splitlines()

    def commands(self, run: Run) -> list[list[str]]:
        return [call for call in run.calls if call[0] != "dpkg-query"]

    def test_install_reads_only_waydroids_lists_installs_the_images_and_starts_the_container(self) -> None:
        run = Run()
        code, lines = self.run_main("install", run)
        self.assertEqual(0, code, lines)
        self.assertEqual(WAYDROID_KEY, self.keyring.read_bytes())
        self.assertIn(f"signed-by={self.keyring}", self.source.read_text(encoding="utf-8"))
        calls = self.commands(run)
        self.assertEqual("update", calls[0][-1])
        self.assertIn(f"Dir::Etc::sourcelist={self.source}", calls[0])
        self.assertEqual(["install", "-y", "--no-remove", "--no-install-recommends"], calls[1][-5:-1])
        self.assertTrue(calls[1][-1].endswith("/caramos-waydroid_1.0_all.deb"))
        self.assertEqual(["system.zip", "vendor.zip"], self.downloads)
        self.assertEqual(b"system-image", (self.images / "system.img").read_bytes())
        self.assertEqual(b"vendor-image", (self.images / "vendor.img").read_bytes())
        self.assertIn(["waydroid", "init", "-f"], calls)
        self.assertEqual(["systemctl", "restart", "waydroid-container.service"], calls[-1])
        state = json.loads(self.state.read_text(encoding="utf-8"))
        self.assertEqual(["libgbinder", "python3-gbinder", "waydroid"], state["added"])
        self.assertEqual(self.sums["system"], state["system_sha256"])
        self.assertEqual([], os.listdir(self.root / "var-tmp"))
        self.assertFalse((self.root / "dl").exists())
        self.assertEqual("PROGRESS 100", lines[-2])

    def test_install_again_downloads_only_newer_images(self) -> None:
        self.run_main("install", Run())
        (self.work).mkdir(parents=True)
        (self.work / "waydroid.cfg").write_text("[waydroid]\n", encoding="utf-8")
        self.downloads.clear()
        run = Run(installed=("waydroid", "caramos-waydroid"))
        code, lines = self.run_main("install", run)
        self.assertEqual(0, code, lines)
        self.assertEqual([], self.downloads)
        self.assertNotIn(["waydroid", "init", "-f"], self.commands(run))
        # Packages that were there before this install are not counted as its own.
        self.assertEqual(["libgbinder", "python3-gbinder", "waydroid"],
                         json.loads(self.state.read_text(encoding="utf-8"))["added"])

    def test_a_download_finished_by_an_earlier_install_is_not_downloaded_again(self) -> None:
        self.content = {"system": b"system-image", "vendor": b"vendor-image"}
        (self.root / "dl").mkdir()
        with zipfile.ZipFile(self.root / "dl/system.zip", "w") as zipped:
            zipped.writestr(zipfile.ZipInfo("system.img", date_time=ZIP_TIME), b"system-image")
        size = (self.root / "dl/system.zip").stat().st_size
        with patch.dict(SYSTEM, size=size):
            code, lines = self.run_main("install", Run())
        self.assertEqual(0, code, lines)
        self.assertEqual(["vendor.zip"], [name for name in self.downloads if name != "system.zip"])
        self.assertNotIn("system.zip", self.downloads)
        self.assertEqual(b"system-image", (self.images / "system.img").read_bytes())

    def test_in_a_virtual_machine_android_draws_in_software(self) -> None:
        def run(args, **kwargs):
            if list(args[:2]) == ["waydroid", "init"]:
                self.work.mkdir(parents=True, exist_ok=True)
                (self.work / "waydroid.cfg").write_text("[waydroid]\narch = x86_64\n", encoding="utf-8")
            return fake(args, **kwargs)
        fake = Run()
        code, lines = self.run_main("install", run, vm=True)
        self.assertEqual(0, code, lines)
        config = (self.work / "waydroid.cfg").read_text(encoding="utf-8")
        self.assertIn("ro.hardware.gralloc = default\nro.hardware.egl = swiftshader\n", config)
        self.assertIn(["waydroid", "upgrade", "--offline"], fake.calls)

    def test_android_gets_the_computers_time_zone_and_language(self) -> None:
        locale = self.root / "locale"
        locale.write_text('LANG="vi_VN.UTF-8"\n', encoding="utf-8")

        def run(args, **kwargs):
            if list(args[:2]) == ["waydroid", "init"]:
                self.work.mkdir(parents=True, exist_ok=True)
                (self.work / "waydroid.cfg").write_text("[waydroid]\narch = x86_64\n", encoding="utf-8")
            if args[0] == "timedatectl":
                return type("Done", (), {"returncode": 0, "stdout": "Asia/Ho_Chi_Minh\n"})()
            return fake(args, **kwargs)
        fake = Run()
        with patch.object(recipe, "LOCALE_FILE", locale):
            code, lines = self.run_main("install", run)
        self.assertEqual(0, code, lines)
        config = (self.work / "waydroid.cfg").read_text(encoding="utf-8")
        self.assertIn("[properties]\npersist.sys.timezone = Asia/Ho_Chi_Minh\npersist.sys.locale = vi-VN\n", config)
        self.assertNotIn("swiftshader", config)

    def test_a_failed_install_takes_the_repository_away(self) -> None:
        code, lines = self.run_main("install", Run(fail=("apt-get",)))
        self.assertEqual(1, code)
        self.assertEqual("Waydroid could not be installed: apt-get could not read Waydroid's repository", lines[-1])
        self.assertFalse(self.keyring.exists() or self.source.exists())

    def test_an_image_that_does_not_match_its_sha256_is_refused(self) -> None:
        def download(image: dict, target: Path, _first: int, _last: int) -> None:
            with zipfile.ZipFile(target, "w") as zipped:
                zipped.writestr("system.img", b"changed on the way")
        with patch.object(self, "download", side_effect=download):
            code, lines = self.run_main("install", Run())
        self.assertEqual(1, code)
        self.assertIn("does not match the sha256 of Waydroid's update server", lines[-1])
        self.assertFalse((self.images / "system.img").exists())
        self.assertEqual([], os.listdir(self.root / "var-tmp"))
        self.assertEqual([], os.listdir(self.root / "dl"))

    def test_remove_takes_waydroid_its_libraries_images_and_repository(self) -> None:
        self.run_main("install", Run())
        (self.work / "rootfs").mkdir(parents=True)
        (self.root / "dl").mkdir()
        (self.root / "dl/system.zip").write_bytes(b"part of a download")
        run = Run(installed=("caramos-waydroid", "waydroid", "libgbinder", "python3-gbinder", "libglibutil"))
        with patch.object(recipe, "users", return_value=[]), patch.object(recipe, "mounts_below", return_value=[]):
            code, lines = self.run_main("remove", run)
        self.assertEqual(0, code, lines)
        purge = next(call for call in run.calls if "purge" in call)
        # libglibutil was there before the install (not in its state): it stays.
        self.assertEqual(["caramos-waydroid", "waydroid", "libgbinder", "python3-gbinder"], purge[purge.index("-y") + 1:])
        for path in (self.keyring, self.source, self.images, self.work, self.state, self.images.parent, self.root / "dl"):
            self.assertFalse(path.exists(), path)


class UserDataTests(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name) / "home"
        self.share = self.home / ".local/share"
        (self.share / "waydroid/data/media").mkdir(parents=True)
        (self.share / "waydroid/data/media/photo.jpg").write_bytes(b"x")
        (self.share / "applications").mkdir()
        for name in ("waydroid.org.fdroid.fdroid.desktop", "firefox.desktop"):
            (self.share / "applications" / name).write_text("[Desktop Entry]\n", encoding="utf-8")

    def test_deletes_android_and_its_menu_entries_only(self) -> None:
        recipe.forget_user_android(str(self.home))
        self.assertFalse((self.share / "waydroid").exists())
        self.assertEqual(["firefox.desktop"], os.listdir(self.share / "applications"))

    def test_never_follows_a_link_in_the_home_folder(self) -> None:
        elsewhere = self.home.parent / "elsewhere"
        shutil.move(str(self.home / ".local"), str(elsewhere))
        (self.home / ".local").symlink_to(elsewhere)
        recipe.forget_user_android(str(self.home))
        self.assertTrue((elsewhere / "share/waydroid/data/media/photo.jpg").exists())
        self.assertTrue((elsewhere / "share/applications/waydroid.org.fdroid.fdroid.desktop").exists())

    def test_a_link_named_waydroid_is_removed_not_followed(self) -> None:
        target = self.home.parent / "keep"
        target.mkdir()
        (target / "file").write_text("x", encoding="utf-8")
        shutil.rmtree(self.share / "waydroid")
        (self.share / "waydroid").symlink_to(target)
        recipe.forget_user_android(str(self.home))
        self.assertFalse((self.share / "waydroid").is_symlink())
        self.assertTrue((target / "file").exists())

    def test_a_home_without_android_is_fine(self) -> None:
        recipe.forget_user_android(str(self.home.parent / "nobody"))

    def test_mounts_below_reads_the_deepest_first(self) -> None:
        mounts = self.home.parent / "mounts"
        mounts.write_text("/dev/loop1 /var/lib/waydroid/rootfs ext4 ro 0 0\n"
                          "/dev/loop2 /var/lib/waydroid/rootfs/vendor ext4 ro 0 0\n"
                          "/dev/sda1 /var/lib/waydroidx ext4 rw 0 0\n"
                          "tmpfs /run tmpfs rw 0 0\n", encoding="utf-8")
        self.assertEqual(["/var/lib/waydroid/rootfs/vendor", "/var/lib/waydroid/rootfs"],
                         recipe.mounts_below(Path("/var/lib/waydroid"), mounts))


@unittest.skipUnless(shutil.which("bash"), "bash is needed")
class LauncherTests(unittest.TestCase):
    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.home = Path(folder.name)
        self.tools = self.home / "bin"
        self.tools.mkdir()
        self.tool("notify-send", 'echo "notify $*" >> "$HOME/log"')
        self.tool("waydroid", 'echo "waydroid $*" >> "$HOME/log"; [ "$1" = status ] && cat "$HOME/status" 2>/dev/null; exit 0')
        self.tool("weston", 'echo "weston $*" >> "$HOME/log"')

    def tool(self, name: str, body: str) -> None:
        (self.tools / name).write_text(f"#!/bin/sh\n{body}\n", encoding="utf-8")
        (self.tools / name).chmod(0o755)

    def bash(self, script: str, lang: str = "vi_VN.UTF-8") -> subprocess.CompletedProcess:
        env = {"HOME": str(self.home), "PATH": f"{self.tools}:/usr/bin:/bin", "LANG": lang,
               "XDG_RUNTIME_DIR": str(self.home / "run")}
        return subprocess.run(["bash", "-c", f". '{LAUNCHER}'\n{script}"], capture_output=True, text=True, timeout=60,
                              env=env)

    def test_help_lists_its_commands(self) -> None:
        result = subprocess.run([str(LAUNCHER), "--help"], capture_output=True, text=True, timeout=30,
                                env={"HOME": str(self.home), "PATH": "/usr/bin:/bin"})
        self.assertEqual(0, result.returncode, result.stderr)
        for command in ("  open ", "  waydroid ARGS", "  stop "):
            self.assertIn(command, result.stdout)
        self.assertFalse((self.home / ".cache").exists())

    def test_sourcing_runs_nothing(self) -> None:
        result = self.bash("echo sourced")
        self.assertEqual(0, result.returncode, result.stderr)
        self.assertEqual("sourced\n", result.stdout)

    def test_android_stopping_on_its_own_ends_the_watch_with_a_message(self) -> None:
        # Stopped before it starts is not a failure; stopped after running, three checks in a row, is.
        self.tool("waydroid", 'n=$(cat "$HOME/n" 2>/dev/null || echo 0); echo $((n + 1)) > "$HOME/n"; '
                              '[ "$1" = status ] || exit 0; '
                              'if [ "$n" -lt 2 ] || [ "$n" -gt 3 ]; then s=STOPPED; else s=RUNNING; fi; '
                              'printf "Session:\\tRUNNING\\nContainer:\\t%s\\n" "$s"')
        result = self.bash("WATCH_INTERVAL=0.01; watch_android; cat \"$HOME/n\"")
        self.assertEqual(0, result.returncode, result.stderr)
        self.assertEqual("7\n", result.stdout)
        self.assertIn("notify -a Waydroid", (self.home / "log").read_text(encoding="utf-8"))
        self.assertIn("Android vừa tự dừng", result.stderr)

    def test_window_is_16_9_within_the_screen(self) -> None:
        for screen, size in (("1920x1080", "1600 900"), ("1366x768", "1158 652"), ("1280x1024", "1088 612"),
                             ("3840x2160", "1600 900")):
            self.tool("xrandr", f'echo "Screen 0: minimum 8 x 8"; echo "Virtual-1 connected primary {screen}+0+0 0mm x 0mm"')
            result = self.bash("window_size")
            self.assertEqual(f"{size}\n", result.stdout, screen)

    def test_android_app_entries_are_pointed_at_the_launcher(self) -> None:
        apps = self.home / ".local/share/applications"
        apps.mkdir(parents=True)
        (apps / "waydroid.org.fdroid.fdroid.desktop").write_text(
            "[Desktop Entry]\nExec=waydroid app launch org.fdroid.fdroid\n\n[Desktop Action app-settings]\n"
            "Exec=waydroid app intent android.settings.APPLICATION_DETAILS_SETTINGS package:org.fdroid.fdroid\n",
            encoding="utf-8")
        (apps / "firefox.desktop").write_text("[Desktop Entry]\nExec=waydroid app launch x\n", encoding="utf-8")
        result = self.bash("fix_menu_entries; fix_menu_entries")
        self.assertEqual(0, result.returncode, result.stderr)
        text = (apps / "waydroid.org.fdroid.fdroid.desktop").read_text(encoding="utf-8")
        self.assertIn(f"Exec={recipe.LAUNCHER} waydroid app launch org.fdroid.fdroid\n", text)
        self.assertIn(f"Exec={recipe.LAUNCHER} waydroid app intent android.settings", text)
        self.assertEqual("[Desktop Entry]\nExec=waydroid app launch x\n", (apps / "firefox.desktop").read_text(encoding="utf-8"))

    def test_open_says_in_vietnamese_when_android_was_not_downloaded(self) -> None:
        (self.home / "status").write_text("WayDroid is not initialized, run \"waydroid init\"\n", encoding="utf-8")
        result = self.bash("cmd_open")
        self.assertEqual(1, result.returncode)
        log = (self.home / "log").read_text(encoding="utf-8")
        self.assertIn("notify -a Waydroid -i /usr/share/caramos-app-center/icons/waydroid.png Waydroid Android trong Waydroid chưa", log)
        self.assertNotIn("weston", log)
        result = self.bash("cmd_open", lang="en_US.UTF-8")
        self.assertIn("Waydroid's Android has not been downloaded", result.stderr)

    def test_open_starts_weston_on_x11_with_its_own_socket(self) -> None:
        (self.home / "run").mkdir()
        self.tool("xrandr", 'echo "Virtual-1 connected primary 1366x768+0+0"')
        # A Weston that makes its socket and stays until the test's Android ends.
        self.tool("weston", 'echo "weston $*" >> "$HOME/log"; python3 -c "import socket,sys; s=socket.socket(socket.AF_UNIX); '
                            's.bind(sys.argv[1])" "$XDG_RUNTIME_DIR/caramos-waydroid"; sleep 30')
        result = self.bash("cmd_open")
        self.assertEqual(0, result.returncode, result.stderr)
        log = (self.home / "log").read_text(encoding="utf-8").splitlines()
        self.assertIn("weston --backend=x11 --shell=kiosk --no-config --idle-time=0 --socket=caramos-waydroid "
                      "--width=1158 --height=652", log)
        self.assertIn("waydroid show-full-ui", log)
        self.assertEqual("waydroid session stop", log[-1])
        self.assertFalse((self.home / "run/caramos-waydroid.pid").exists())

    def test_a_stopped_launcher_closes_the_window_and_stops_android(self) -> None:
        # Logging out sends the launcher SIGTERM: Weston must not stay behind as an empty window.
        (self.home / "run").mkdir()
        self.tool("xrandr", 'echo "Virtual-1 connected primary 1366x768+0+0"')
        self.tool("weston", 'echo "weston $*" >> "$HOME/log"; exec python3 -c "import socket,sys,time; '
                            's=socket.socket(socket.AF_UNIX); s.bind(sys.argv[1]); time.sleep(60)" '
                            '"$XDG_RUNTIME_DIR/caramos-waydroid"')
        # Its show-full-ui ends when the session stops, as Waydroid's does.
        self.tool("waydroid", 'echo "waydroid $*" >> "$HOME/log"; [ "$1" = show-full-ui ] && exec sleep 61.25; '
                              '[ "$1" = session ] && pkill -xf "sleep 61.25"; exit 0')
        env = {"HOME": str(self.home), "PATH": f"{self.tools}:/usr/bin:/bin", "LANG": "vi_VN.UTF-8",
               "XDG_RUNTIME_DIR": str(self.home / "run")}
        launcher = subprocess.Popen(["bash", "-c", f". '{LAUNCHER}'\ncmd_open"], env=env,
                                    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        pid_file = self.home / "run/caramos-waydroid.pid"
        for _ in range(100):
            if pid_file.exists() and "show-full-ui" in (self.home / "log").read_text(encoding="utf-8"):
                break
            time.sleep(0.1)
        weston = int(pid_file.read_text(encoding="utf-8"))
        launcher.terminate()
        self.assertEqual(0, launcher.wait(timeout=30))
        self.assertFalse(pid_file.exists())
        self.assertIn("waydroid session stop", (self.home / "log").read_text(encoding="utf-8").splitlines())
        for _ in range(50):
            if not Path(f"/proc/{weston}").exists() or "Z" in Path(f"/proc/{weston}/stat").read_text().split()[2]:
                break
            time.sleep(0.1)
        else:
            self.fail("Weston still runs")


if __name__ == "__main__":
    unittest.main()
