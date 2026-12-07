"""The CHITUP Office recipe: it installs only a real AppImage, goes on with a cut download, never leaves a launcher
without one, and removes whatever half state is left, also the menu entry CHITUP Office adds for each user."""

from __future__ import annotations

import contextlib
import http.client
import importlib.machinery
import importlib.util
import io
import os
import tempfile
import types
import unittest
import urllib.error
from pathlib import Path
from unittest.mock import patch

RECIPE = Path(__file__).parents[1] / "usr/share/caramos-app-center/recipes/chitup-office"
_loader = importlib.machinery.SourceFileLoader("chitup_office_recipe", str(RECIPE))
recipe = importlib.util.module_from_spec(importlib.util.spec_from_loader(_loader.name, _loader))
_loader.exec_module(recipe)
RECIPE_USER_HOMES = recipe.user_homes

# ELF64 header start, then the AppImage type-2 magic at offset 8.
ELF_APPIMAGE = b"\x7fELF" + b"\x02\x01\x01\x00" + b"AI\x02" + b"\x00" * 64


def fetcher(content: bytes, calls: list | None = None):
    def fetch(url: str, out) -> None:
        if calls is not None:
            calls.append(url)
        out.write(content)
    return fetch


def failing_fetch(url: str, out) -> None:
    out.write(b"half")
    raise OSError("connection reset")


class TempRoot(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        root = Path(self.tmp.name)
        self.appimage = root / "opt/chitup-office/CHITUP-Office.AppImage"
        self.launcher = root / "applications/chitup-office.desktop"
        self.homes: list[str] = []
        for name, value in (("APPIMAGE", self.appimage), ("LAUNCHER", self.launcher), ("MIN_BYTES", 16),
                            ("OWNER", (os.getuid(), os.getgid())), ("RETRY_PAUSE", 0),
                            ("user_homes", lambda: self.homes)):
            patcher = patch.object(recipe, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)

    def leftovers(self) -> list[str]:
        return sorted(str(p) for p in Path(self.tmp.name).rglob("*") if p.is_file())


class RecipeTests(TempRoot):

    def test_installs_the_appimage_and_a_launcher_with_the_app_center_icon(self) -> None:
        with contextlib.redirect_stdout(io.StringIO()):
            recipe.install(fetch=fetcher(ELF_APPIMAGE))
        self.assertEqual(ELF_APPIMAGE, self.appimage.read_bytes())
        self.assertEqual(0o755, self.appimage.stat().st_mode & 0o777)
        text = self.launcher.read_text(encoding="utf-8")
        lines = text.splitlines()
        for line in ("Name=CHITUP Office", f"Exec={self.appimage} %F", "Terminal=false", "Categories=Office;",
                     "Icon=/usr/share/caramos-app-center/icons/chitup-office.svg", "Type=Application",
                     "StartupWMClass=chitup-office",   # the class of CHITUP Office's window, as wmctrl shows it
                     "Comment=Documents, spreadsheets, slides and PDF",
                     "Comment[vi]=Văn bản, bảng tính, trình chiếu và PDF"):
            self.assertIn(line, lines)
        self.assertNotIn("MimeType", text)
        self.assertEqual(2, len(self.leftovers()))

    def test_refuses_an_html_page_and_installs_nothing(self) -> None:
        page = b"<!DOCTYPE html><html><body>" + b"x" * 200 + b"</body></html>"
        with contextlib.redirect_stdout(io.StringIO()), self.assertRaises(recipe.RecipeError):
            recipe.install(fetch=fetcher(page))
        self.assertEqual([], self.leftovers())

    def test_refuses_a_file_too_small_or_too_big(self) -> None:
        with contextlib.redirect_stdout(io.StringIO()):
            with patch.object(recipe, "MIN_BYTES", len(ELF_APPIMAGE) + 1), self.assertRaises(recipe.RecipeError):
                recipe.install(fetch=fetcher(ELF_APPIMAGE))
            with patch.object(recipe, "MAX_BYTES", len(ELF_APPIMAGE) - 1), self.assertRaises(recipe.RecipeError):
                recipe.install(fetch=fetcher(ELF_APPIMAGE))
        self.assertEqual([], self.leftovers())

    def test_a_failed_download_leaves_no_file_and_no_launcher(self) -> None:
        with contextlib.redirect_stdout(io.StringIO()), self.assertRaises(OSError):
            recipe.install(fetch=failing_fetch)
        self.assertEqual([], self.leftovers())

    def test_a_failed_reinstall_keeps_the_old_copy(self) -> None:
        with contextlib.redirect_stdout(io.StringIO()):
            recipe.install(fetch=fetcher(ELF_APPIMAGE))
            with self.assertRaises(recipe.RecipeError):
                recipe.install(fetch=fetcher(b"<html>" + b"x" * 100))
        self.assertEqual(ELF_APPIMAGE, self.appimage.read_bytes())
        self.assertEqual(2, len(self.leftovers()))

    def test_reinstall_replaces_the_file_atomically(self) -> None:
        with contextlib.redirect_stdout(io.StringIO()):
            recipe.install(fetch=fetcher(ELF_APPIMAGE))
        newer = ELF_APPIMAGE + b"newer"
        with open(self.appimage, "rb") as running, contextlib.redirect_stdout(io.StringIO()), \
                patch.object(recipe.os, "replace", wraps=os.replace) as replace:
            recipe.install(fetch=fetcher(newer))
            self.assertEqual(ELF_APPIMAGE, running.read())  # the open copy is the old inode, still whole
        replace.assert_any_call(unittest.mock.ANY, self.appimage)
        self.assertEqual(newer, self.appimage.read_bytes())
        self.assertEqual(2, len(self.leftovers()))

    def test_remove_cleans_a_half_installed_machine(self) -> None:
        self.launcher.parent.mkdir(parents=True)
        self.launcher.write_text("[Desktop Entry]\n")
        with contextlib.redirect_stdout(io.StringIO()):
            recipe.remove()  # launcher without the file
            self.assertFalse(self.launcher.exists())
            self.appimage.parent.mkdir(parents=True)
            self.appimage.write_bytes(ELF_APPIMAGE)
            recipe.remove()  # file without the launcher
            recipe.remove()  # nothing at all
        self.assertFalse(self.appimage.exists())
        self.assertFalse(self.appimage.parent.exists())
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(0, recipe.main(["chitup-office", "remove"]))

    def killed_run_leftovers(self) -> list[Path]:
        """What a run killed in the middle leaves: a part of the download and a launcher not moved in place."""

        self.appimage.parent.mkdir(parents=True, exist_ok=True)
        self.launcher.parent.mkdir(parents=True, exist_ok=True)
        part = self.appimage.parent / ".download.k1ll3d"
        part.write_bytes(b"x" * 4096)
        new = self.launcher.with_name(self.launcher.name + ".new")
        new.write_text("[Desktop Entry]\n")
        return [part, new]

    def test_install_clears_what_a_killed_run_left(self) -> None:
        left = self.killed_run_leftovers()
        with contextlib.redirect_stdout(io.StringIO()):
            recipe.install(fetch=fetcher(ELF_APPIMAGE))
        self.assertFalse(any(path.exists() for path in left))
        self.assertEqual(sorted([str(self.appimage), str(self.launcher)]), self.leftovers())

    def test_remove_clears_what_a_killed_run_left(self) -> None:
        left = self.killed_run_leftovers()
        self.appimage.write_bytes(ELF_APPIMAGE)
        with contextlib.redirect_stdout(io.StringIO()):
            recipe.remove()
        self.assertFalse(any(path.exists() for path in left))
        self.assertFalse(self.appimage.parent.exists())
        self.assertEqual([], self.leftovers())

    def test_a_link_where_the_folder_goes_is_refused(self) -> None:
        elsewhere = Path(self.tmp.name) / "elsewhere"
        elsewhere.mkdir()
        self.appimage.parent.parent.mkdir(parents=True)
        self.appimage.parent.symlink_to(elsewhere)
        calls: list = []
        with contextlib.redirect_stdout(io.StringIO()), self.assertRaisesRegex(recipe.RecipeError, "not a folder"):
            recipe.install(fetch=fetcher(ELF_APPIMAGE, calls))
        self.assertEqual([], calls)
        self.assertEqual([], list(elsewhere.iterdir()))
        self.assertTrue(self.appimage.parent.is_symlink())

    def test_the_folder_is_roots_and_0755(self) -> None:
        self.appimage.parent.mkdir(parents=True)
        self.appimage.parent.chmod(0o777)
        with contextlib.redirect_stdout(io.StringIO()):
            recipe.install(fetch=fetcher(ELF_APPIMAGE))
        self.assertEqual(0o755, self.appimage.parent.stat().st_mode & 0o7777)
        # The test may run as root (the ISO build does), so OWNER is set relative to the folder's real owner.
        info = self.appimage.parent.stat()
        theirs, someone_else = (info.st_uid, info.st_gid), (info.st_uid + 1, info.st_gid + 1)
        for owner, expected in ((someone_else, [someone_else]), (theirs, [])):
            chowned: list = []
            with self.subTest(owner=owner), contextlib.redirect_stdout(io.StringIO()), \
                    patch.object(recipe, "OWNER", owner), \
                    patch.object(recipe.os, "fchown", lambda fd, uid, gid: chowned.append((uid, gid))):
                recipe.install(fetch=fetcher(ELF_APPIMAGE))
            self.assertEqual(expected, chowned)

    def test_main_reports_a_failure_on_the_last_line_and_exits_non_zero(self) -> None:
        out = io.StringIO()
        with contextlib.redirect_stdout(out), patch.object(recipe, "download", failing_fetch):
            self.assertEqual(1, recipe.main(["chitup-office", "install"]))
        self.assertIn("could not be installed", out.getvalue().splitlines()[-1])

    def test_main_reports_a_broken_http_answer_in_one_line(self) -> None:
        def broken(url: str, out) -> None:
            raise http.client.IncompleteRead(b"part", 100)

        out = io.StringIO()
        with contextlib.redirect_stdout(out), patch.object(recipe, "download", broken):
            self.assertEqual(1, recipe.main(["chitup-office", "install"]))
        self.assertIn("could not be installed", out.getvalue().splitlines()[-1])
        self.assertEqual([], self.leftovers())

    def test_download_is_https_only(self) -> None:
        self.assertTrue(recipe.URL.startswith("https://"))


class FakeResponse(io.BytesIO):
    """An answer of the vendor's server: its status and headers, its body, and maybe a reset after the body."""

    def __init__(self, content: bytes, length: int | None, *, status: int = 200, reset: bool = False,
                 **headers: str) -> None:
        super().__init__(content)
        self.status = status
        self.reset = reset
        self.headers = http.client.HTTPMessage()
        if length is not None:
            self.headers["Content-Length"] = str(length)
        for name, value in headers.items():
            self.headers[name.replace("_", "-")] = value

    def read(self, size: int = -1) -> bytes:
        chunk = super().read(size)
        if not chunk and self.reset:
            raise ConnectionResetError("connection reset by peer")
        return chunk

    def __enter__(self):
        return self

    def __exit__(self, *exc) -> None:
        self.close()


class Server:
    """A fake urlopen: gives the answers in turn (the last one again and again) and keeps every request."""

    def __init__(self, *answers) -> None:
        self.answers = list(answers)
        self.requests: list = []

    def __call__(self, request, timeout=None):
        self.requests.append(request)
        answer = self.answers.pop(0) if len(self.answers) > 1 else self.answers[0]
        if isinstance(answer, BaseException):
            raise answer
        return answer() if callable(answer) else answer


SIZE = len(ELF_APPIMAGE)
ETAG = '"692e1f5a-b0c4d40"'
MODIFIED = "Thu, 27 Nov 2026 03:00:00 GMT"


class DownloadTests(TempRoot):
    """The real `download` over a fake urlopen: no test here can reach the network."""

    def run_install(self, content: bytes | None = None, length: int | None = None, *, server: Server | None = None):
        def refuse(*args, **kwargs):
            raise AssertionError("network")
        server = server or Server(lambda: FakeResponse(content, length))
        out = io.StringIO()
        with patch.object(recipe.urllib.request, "urlopen", server), patch("socket.socket", refuse), \
                contextlib.redirect_stdout(out):
            try:
                recipe.install()
            finally:
                self.said = out.getvalue().splitlines()
        return server

    def test_a_download_that_stops_early_every_time_installs_nothing(self) -> None:
        with self.assertRaisesRegex(recipe.RecipeError, "stopped early"):
            server = Server(lambda: FakeResponse(ELF_APPIMAGE, SIZE + 1000))
            self.run_install(server=server)
        self.assertEqual(recipe.ATTEMPTS, len(server.requests))
        self.assertIn("Download interrupted, trying again (5 of 5)", self.said)
        self.assertEqual([], self.leftovers())

    def test_a_cut_download_goes_on_from_where_it_stopped(self) -> None:
        server = self.run_install(server=Server(
            FakeResponse(ELF_APPIMAGE[:30], SIZE, reset=True, ETag=ETAG, Last_Modified=MODIFIED),
            FakeResponse(ELF_APPIMAGE[30:], SIZE - 30, status=206, Content_Range=f"bytes 30-{SIZE - 1}/{SIZE}")))
        self.assertEqual(ELF_APPIMAGE, self.appimage.read_bytes())
        self.assertEqual(2, len(server.requests))
        self.assertIsNone(server.requests[0].get_header("Range"))
        self.assertEqual(("bytes=30-", ETAG), (server.requests[1].get_header("Range"),
                                               server.requests[1].get_header("If-range")))
        self.assertIn("Download interrupted, trying again (2 of 5)", self.said)
        self.assertTrue(self.launcher.exists())

    def test_an_answer_shorter_than_announced_goes_on_too_and_uses_the_date_without_an_etag(self) -> None:
        server = self.run_install(server=Server(
            FakeResponse(ELF_APPIMAGE[:40], SIZE, Last_Modified=MODIFIED),
            FakeResponse(ELF_APPIMAGE[40:], SIZE - 40, status=206, Content_Range=f"bytes 40-{SIZE - 1}/{SIZE}")))
        self.assertEqual(ELF_APPIMAGE, self.appimage.read_bytes())
        self.assertEqual(("bytes=40-", MODIFIED), (server.requests[1].get_header("Range"),
                                                   server.requests[1].get_header("If-range")))

    def test_a_server_that_ignores_the_range_sends_it_all_again_and_the_download_starts_over(self) -> None:
        server = self.run_install(server=Server(
            FakeResponse(ELF_APPIMAGE[:30], SIZE, reset=True, ETag=ETAG),
            FakeResponse(ELF_APPIMAGE, SIZE, ETag=ETAG)))
        self.assertEqual("bytes=30-", server.requests[1].get_header("Range"))
        self.assertEqual(ELF_APPIMAGE, self.appimage.read_bytes())   # not the first 30 bytes twice

    def test_a_part_that_starts_somewhere_else_is_refused(self) -> None:
        with self.assertRaisesRegex(recipe.RecipeError, "wrong part"):
            self.run_install(server=Server(
                FakeResponse(ELF_APPIMAGE[:30], SIZE, reset=True, ETag=ETAG),
                FakeResponse(ELF_APPIMAGE, SIZE, status=206, Content_Range=f"bytes 0-{SIZE - 1}/{SIZE}")))
        self.assertEqual([], self.leftovers())

    def test_an_error_on_every_attempt_fails_with_that_error_and_leaves_nothing(self) -> None:
        server = Server(urllib.error.URLError("Temporary failure in name resolution"))
        with self.assertRaises(urllib.error.URLError):
            self.run_install(server=server)
        self.assertEqual(recipe.ATTEMPTS, len(server.requests))
        self.assertEqual([], self.leftovers())

    def test_a_download_of_the_announced_length_installs(self) -> None:
        server = self.run_install(ELF_APPIMAGE, SIZE)
        self.assertEqual(ELF_APPIMAGE, self.appimage.read_bytes())
        self.assertTrue(self.launcher.exists())
        self.assertEqual(1, len(server.requests))
        self.assertFalse(any(line.startswith("Download interrupted") for line in self.said))

    def test_no_content_length_keeps_only_the_size_bounds(self) -> None:
        self.run_install(ELF_APPIMAGE, None)
        self.assertEqual(ELF_APPIMAGE, self.appimage.read_bytes())

    def test_a_stream_bigger_than_the_limit_is_aborted(self) -> None:
        with patch.object(recipe, "MAX_BYTES", 32), self.assertRaisesRegex(recipe.RecipeError, "bigger"):
            self.run_install(ELF_APPIMAGE, None)
        self.assertEqual([], self.leftovers())


VENDOR_LAUNCHER = """[Desktop Entry]
Name=CHITUP OFFICE
Exec="{exec}" %F
Terminal=false
Type=Application
Icon=chitup-office
StartupWMClass=chitup-office
MimeType=application/vnd.openxmlformats-officedocument.wordprocessingml.document;application/pdf;
Categories=Office;
"""


class UserIntegrationTests(TempRoot):
    """CHITUP Office adds a launcher and icons of its own to each user's menu the first time it runs."""

    def setUp(self) -> None:
        super().setUp()
        self.home = Path(self.tmp.name) / "home/an"
        self.homes.append(str(self.home))
        share = self.home / ".local/share"
        self.user_launcher = share / "applications/chitup-office.desktop"
        self.user_launcher.parent.mkdir(parents=True)
        self.user_launcher.write_text(VENDOR_LAUNCHER.format(exec=self.appimage), encoding="utf-8")
        self.mimeinfo = share / "applications/mimeinfo.cache"
        self.mimeinfo.write_text("[MIME Cache]\napplication/pdf=chitup-office.desktop;\n")
        self.icons = [share / "icons/hicolor/256x256/apps/chitup-office.png",
                      share / "icons/hicolor/scalable/apps/chitup-office.svg"]
        self.other_icon = share / "icons/hicolor/256x256/apps/other.png"
        for path in (*self.icons, self.other_icon):
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(b"icon")
        self.data = share / "chitup-office/settings.json"
        self.data.parent.mkdir()
        self.data.write_text("{}")
        self.appimage.parent.mkdir(parents=True)
        self.appimage.write_bytes(ELF_APPIMAGE)

    def remove(self) -> int:
        open_fds = len(os.listdir("/proc/self/fd"))
        with contextlib.redirect_stdout(io.StringIO()):
            code = recipe.main(["chitup-office", "remove"])
        self.assertEqual(open_fds, len(os.listdir("/proc/self/fd")))   # every folder it opened is closed
        return code

    def test_remove_takes_the_menu_entry_and_icons_chitup_office_added_for_itself(self) -> None:
        self.assertEqual(0, self.remove())
        self.assertFalse(self.user_launcher.exists())
        self.assertFalse(any(path.exists() for path in self.icons))
        # The user's data, another app's icon and GIO's cache stay.
        self.assertEqual("{}", self.data.read_text())
        self.assertTrue(self.other_icon.exists())
        self.assertTrue(self.mimeinfo.exists())

    def test_a_launcher_of_another_copy_stays_with_its_icons(self) -> None:
        self.user_launcher.write_text(VENDOR_LAUNCHER.format(exec=self.home / "Apps/CHITUP.AppImage"))
        self.assertEqual(0, self.remove())
        self.assertTrue(self.user_launcher.exists())
        self.assertTrue(all(path.exists() for path in self.icons))
        self.assertFalse(self.appimage.exists())

    def test_links_are_never_followed(self) -> None:
        elsewhere = Path(self.tmp.name) / "elsewhere"
        elsewhere.mkdir()
        target = elsewhere / "chitup-office.desktop"
        target.write_text(VENDOR_LAUNCHER.format(exec=self.appimage))
        icon = elsewhere / "chitup-office.png"
        icon.write_bytes(b"icon")
        # An icon that is a link stays, and so does what it points at; the real icon and launcher go.
        self.icons[0].unlink()
        self.icons[0].symlink_to(icon)
        self.assertEqual(0, self.remove())
        self.assertTrue(self.icons[0].is_symlink() and icon.exists())
        self.assertFalse(self.icons[1].exists() or self.user_launcher.exists())
        # A launcher that is a link to a matching file stays, and so does the file.
        self.user_launcher.symlink_to(target)
        self.assertEqual(0, self.remove())
        self.assertTrue(self.user_launcher.is_symlink() and target.exists())
        # An applications folder that is a link to a folder with a matching launcher: nothing goes there.
        applications = self.user_launcher.parent
        for path in applications.iterdir():
            path.unlink()
        applications.rmdir()
        applications.symlink_to(elsewhere)
        self.assertEqual(0, self.remove())
        self.assertEqual(VENDOR_LAUNCHER.format(exec=self.appimage), target.read_text())

    def test_a_home_that_cannot_be_read_never_fails_the_remove(self) -> None:
        locked = Path(self.tmp.name) / "home/locked"
        locked.mkdir()
        locked.chmod(0)
        self.addCleanup(locked.chmod, 0o755)
        self.homes[:0] = [str(Path(self.tmp.name) / "home/gone"), str(locked)]
        self.assertEqual(0, self.remove())
        self.assertFalse(self.user_launcher.exists())   # the next home is still cleaned
        self.assertFalse(self.appimage.exists())

    def test_the_homes_are_those_of_people_with_an_account(self) -> None:
        homes = Path(self.tmp.name) / "accounts"
        for name in ("an", "binh", "nobody", "root", "svc"):
            (homes / name).mkdir(parents=True)
        accounts = [types.SimpleNamespace(pw_uid=uid, pw_dir=str(homes / name)) for uid, name in
                    ((1000, "an"), (1001, "binh"), (65534, "nobody"), (0, "root"), (999, "svc"), (1002, "gone"))]
        with patch.object(recipe.pwd, "getpwall", lambda: accounts):
            self.assertEqual([str(homes / "an"), str(homes / "binh")], self.unpatched_user_homes())

    def unpatched_user_homes(self) -> list[str]:
        with patch.object(recipe, "user_homes", RECIPE_USER_HOMES):
            return recipe.user_homes()


class CheckAppImageTests(unittest.TestCase):
    def test_needs_the_elf_and_appimage_magic(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "x"
            with patch.object(recipe, "MIN_BYTES", 8):
                path.write_bytes(ELF_APPIMAGE)
                recipe.check_appimage(path)
                path.write_bytes(b"\x7fELF" + b"\x02\x01\x01\x00" + b"AI\x01" + b"\x00" * 64)  # type 1
                with self.assertRaises(recipe.RecipeError):
                    recipe.check_appimage(path)

    def test_limits(self) -> None:
        self.assertEqual((50 * 1024 * 1024, 1024 * 1024 * 1024), (recipe.MIN_BYTES, recipe.MAX_BYTES))
        self.assertEqual(Path("/opt/chitup-office/CHITUP-Office.AppImage"), recipe.APPIMAGE)
        self.assertEqual(Path("/usr/share/applications/chitup-office.desktop"), recipe.LAUNCHER)


if __name__ == "__main__":
    unittest.main()
