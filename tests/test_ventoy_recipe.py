"""The Ventoy recipe: which release it installs, what it unpacks, and where."""

from __future__ import annotations

import contextlib
import importlib.machinery
import importlib.util
import io
import tarfile
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

RECIPE = Path(__file__).parents[1] / "usr/share/caramos-app-center/recipes/ventoy"
_loader = importlib.machinery.SourceFileLoader("ventoy_recipe", str(RECIPE))
recipe = importlib.util.module_from_spec(importlib.util.spec_from_loader(_loader.name, _loader))
_loader.exec_module(recipe)

DOWNLOAD = "https://github.com/ventoy/Ventoy/releases/download"


def asset(tag: str, name: str, digest: str = "sha256:" + "0" * 64, size: int = 20287824) -> dict:
    return {"name": name, "size": size, "digest": digest, "browser_download_url": f"{DOWNLOAD}/{tag}/{name}"}


def release(tag: str, *assets: dict, prerelease: bool = False, draft: bool = False) -> dict:
    return {"tag_name": tag, "draft": draft, "prerelease": prerelease, "assets": list(assets)}


def archive(path: Path, top: str, extra: list[tarfile.TarInfo] | None = None, program: bool = True) -> Path:
    with tarfile.open(path, "w:gz") as tar:
        def add(name: str, data: bytes = b"", mode: int = 0o644) -> None:
            info = tarfile.TarInfo(name)
            info.size, info.mode = len(data), mode
            tar.addfile(info, io.BytesIO(data))

        folder = tarfile.TarInfo(f"./{top}")
        folder.type, folder.mode = tarfile.DIRTYPE, 0o755
        tar.addfile(folder)
        if program:
            add(f"./{top}/{recipe.PROGRAM}", b"\x7fELF", 0o755)
        add(f"./{top}/README", b"readme")
        for info in extra or []:
            tar.addfile(info, io.BytesIO(b""))
    return path


class ReleaseTests(unittest.TestCase):
    def test_the_newest_stable_release_with_a_checksum(self):
        releases = [
            release("v1.1.20", asset("v1.1.20", "ventoy-1.1.20-linux.tar.gz"), prerelease=True),
            release("v1.1.19", asset("v1.1.19", "ventoy-1.1.19-windows.zip"),
                    asset("v1.1.19", "ventoy-1.1.19-linux.tar.gz", "sha256:" + "a" * 64)),
            release("v1.1.18", asset("v1.1.18", "ventoy-1.1.18-linux.tar.gz", "sha256:" + "b" * 64)),
        ]
        chosen = recipe.newest_asset(releases)
        self.assertEqual((chosen.version, chosen.sha256), ("1.1.19", "a" * 64))

    def test_no_checksum_or_another_address_is_refused(self):
        bad_url = asset("v1.1.19", "ventoy-1.1.19-linux.tar.gz")
        bad_url["browser_download_url"] = "https://evil.example/ventoy-1.1.19-linux.tar.gz"
        with self.assertRaises(RuntimeError):
            recipe.newest_asset([release("v1.1.19", asset("v1.1.19", "ventoy-1.1.19-linux.tar.gz", digest=""))])
        with self.assertRaises(RuntimeError):
            recipe.newest_asset([release("v1.1.19", bad_url)])

    def test_the_pinned_release_when_github_does_not_answer(self):
        with patch.object(recipe, "fetch_releases", side_effect=OSError("rate limited")), \
                contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(recipe.choose_asset(), recipe.PINNED)


class UnpackTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def test_the_top_folder_unpacked(self):
        unpacked = recipe.unpack(archive(self.root / "v.tgz", "ventoy-1.1.19"), "1.1.19", self.root)
        self.assertTrue((unpacked / recipe.PROGRAM).is_file())
        self.assertEqual((unpacked / recipe.PROGRAM).stat().st_mode & 0o777, 0o755)
        self.assertEqual((unpacked / "README").stat().st_mode & 0o777, 0o644)

    def test_links_paths_outside_and_other_folders_are_refused(self):
        link = tarfile.TarInfo("./ventoy-1.1.19/evil")
        link.type, link.linkname = tarfile.SYMTYPE, "/etc/passwd"
        outside = tarfile.TarInfo("./ventoy-1.1.19/../../etc/cron.d/x")
        other = tarfile.TarInfo("./other/file")
        for extra in (link, outside, other):
            with self.subTest(extra.name), self.assertRaises(RuntimeError):
                recipe.unpack(archive(self.root / "bad.tgz", "ventoy-1.1.19", [extra]), "1.1.19", self.root)

    def test_an_archive_without_the_program_is_refused(self):
        with self.assertRaises(RuntimeError):
            recipe.unpack(archive(self.root / "v.tgz", "ventoy-1.1.19", program=False), "1.1.19", self.root)


class InstallTests(unittest.TestCase):
    def test_install_puts_ventoy_in_opt_with_a_launcher_and_remove_takes_both_away(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            target, launcher = root / "opt/ventoy", root / "applications/caramos-ventoy.desktop"
            launcher.parent.mkdir()
            source = archive(root / "v.tgz", "ventoy-1.1.19")

            def fake_download(asset, directory):
                return source

            with patch.object(recipe, "TARGET", target), patch.object(recipe, "LAUNCHER", launcher), \
                    patch.object(recipe, "choose_asset", return_value=recipe.PINNED), \
                    patch.object(recipe, "download", side_effect=fake_download), \
                    contextlib.redirect_stdout(io.StringIO()):
                recipe.install()
                self.assertTrue((target / recipe.PROGRAM).is_file())
                self.assertEqual((target / ".caramos-version").read_text(), "1.1.19\n")
                text = launcher.read_text()
                self.assertIn(f"Exec={target / recipe.PROGRAM}", text)
                self.assertEqual(sorted(p.name for p in target.parent.iterdir()), ["ventoy"])
                recipe.install()   # again: replaces the old one
                self.assertEqual(sorted(p.name for p in target.parent.iterdir()), ["ventoy"])
                recipe.remove()
                self.assertFalse(target.exists())
                self.assertFalse(launcher.exists())


if __name__ == "__main__":
    unittest.main()
