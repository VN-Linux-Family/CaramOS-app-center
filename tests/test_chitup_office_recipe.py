"""The CHITUP Office recipe: it installs only a real AppImage, never leaves a launcher without one, and removes
whatever half state is left."""

from __future__ import annotations

import contextlib
import importlib.machinery
import importlib.util
import io
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

RECIPE = Path(__file__).parents[1] / "usr/share/caramos-app-center/recipes/chitup-office"
_loader = importlib.machinery.SourceFileLoader("chitup_office_recipe", str(RECIPE))
recipe = importlib.util.module_from_spec(importlib.util.spec_from_loader(_loader.name, _loader))
_loader.exec_module(recipe)

# ELF64 header start, then the AppImage type-2 magic at offset 8.
ELF_APPIMAGE = b"\x7fELF" + b"\x02\x01\x01\x00" + b"AI\x02" + b"\x00" * 64


def fetcher(content: bytes):
    def fetch(url: str, target: Path) -> None:
        target.write_bytes(content)
    return fetch


def failing_fetch(url: str, target: Path) -> None:
    target.write_bytes(b"half")
    raise OSError("connection reset")


class TempRoot(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        root = Path(self.tmp.name)
        self.appimage = root / "opt/chitup-office/CHITUP-Office.AppImage"
        self.launcher = root / "applications/chitup-office.desktop"
        for name, value in (("APPIMAGE", self.appimage), ("LAUNCHER", self.launcher), ("MIN_BYTES", 16)):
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
                     "Icon=/usr/share/caramos-app-center/icons/chitup-office.svg", "Type=Application"):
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

    def test_main_reports_a_failure_on_the_last_line_and_exits_non_zero(self) -> None:
        out = io.StringIO()
        with contextlib.redirect_stdout(out), patch.object(recipe, "download", failing_fetch):
            self.assertEqual(1, recipe.main(["chitup-office", "install"]))
        self.assertIn("could not be installed", out.getvalue().splitlines()[-1])

    def test_download_is_https_only(self) -> None:
        self.assertTrue(recipe.URL.startswith("https://"))


class FakeResponse(io.BytesIO):
    def __init__(self, content: bytes, length: int | None) -> None:
        super().__init__(content)
        self.headers = {} if length is None else {"Content-Length": str(length)}

    def __enter__(self):
        return self

    def __exit__(self, *exc) -> None:
        self.close()


class DownloadTests(TempRoot):
    """The real `download` over a fake urlopen: no test here can reach the network."""

    def run_install(self, content: bytes, length: int | None):
        def refuse(*args, **kwargs):
            raise AssertionError("network")
        with patch.object(recipe.urllib.request, "urlopen", lambda *a, **k: FakeResponse(content, length)), \
                patch("socket.socket", refuse), contextlib.redirect_stdout(io.StringIO()):
            recipe.install()

    def test_a_download_that_stops_early_installs_nothing(self) -> None:
        with self.assertRaisesRegex(recipe.RecipeError, "stopped early"):
            self.run_install(ELF_APPIMAGE, len(ELF_APPIMAGE) + 1000)
        self.assertEqual([], self.leftovers())

    def test_a_download_of_the_announced_length_installs(self) -> None:
        self.run_install(ELF_APPIMAGE, len(ELF_APPIMAGE))
        self.assertEqual(ELF_APPIMAGE, self.appimage.read_bytes())
        self.assertTrue(self.launcher.exists())

    def test_no_content_length_keeps_only_the_size_bounds(self) -> None:
        self.run_install(ELF_APPIMAGE, None)
        self.assertEqual(ELF_APPIMAGE, self.appimage.read_bytes())

    def test_a_stream_bigger_than_the_limit_is_aborted(self) -> None:
        with patch.object(recipe, "MAX_BYTES", 32), self.assertRaisesRegex(recipe.RecipeError, "bigger"):
            self.run_install(ELF_APPIMAGE, None)
        self.assertEqual([], self.leftovers())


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
