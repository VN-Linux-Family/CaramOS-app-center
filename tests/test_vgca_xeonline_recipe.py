"""The VGCA_XeOnline recipe: which release it installs, how it checks the download, what it hands to apt."""

from __future__ import annotations

import contextlib
import hashlib
import importlib.machinery
import importlib.util
import io
import tempfile
import unittest
import urllib.error
from pathlib import Path
from unittest.mock import patch

RECIPE = Path(__file__).parents[1] / "usr/share/caramos-app-center/recipes/vgca-xeonline"
_loader = importlib.machinery.SourceFileLoader("vgca_xeonline_recipe", str(RECIPE))
recipe = importlib.util.module_from_spec(importlib.util.spec_from_loader(_loader.name, _loader))
_loader.exec_module(recipe)

DOWNLOAD = "https://github.com/TranManhHungDNO/VGCA_XeOnline/releases/download"


def asset(tag: str, name: str = "vgca-signer.deb", digest: str = "sha256:" + "0" * 64, size: int = 61024342) -> dict:
    return {"name": name, "size": size, "digest": digest, "browser_download_url": f"{DOWNLOAD}/{tag}/{name}"}


def release(tag: str, *assets: dict, prerelease: bool = False, draft: bool = False) -> dict:
    return {"tag_name": tag, "draft": draft, "prerelease": prerelease, "assets": list(assets)}


# What GitHub listed on 2026-11-28 (a part of it): the first "VGCA" release is a pre-release without files.
R_115 = release("v1.1.5", asset("v1.1.5", "vgca-signer-1.0.0-1.x86_64.rpm", size=47104979),
                asset("v1.1.5", digest="sha256:6b967fb7b5a34368845d8ce490b57fd79850b4e6176ec0c028cdeeeddc0039d3"))
R_113 = release("v1.1.3", asset("v1.1.3", digest="sha256:bc3b489d0624f3c5418721dd389f77af4ca4f0b59e8591d91c43bb517aa727bc",
                                size=59887794))
R_FIRST = release("VGCA", prerelease=True)


class NewestAssetTests(unittest.TestCase):
    def test_takes_the_deb_of_the_newest_release(self) -> None:
        self.assertEqual(recipe.PINNED, recipe.newest_asset([R_FIRST, R_113, R_115]))

    def test_never_a_draft_or_pre_release(self) -> None:
        draft = release("v1.2.0", asset("v1.2.0"), draft=True)
        pre = release("v1.2.1", asset("v1.2.1"), prerelease=True)
        self.assertEqual("1.1.3", recipe.newest_asset([draft, pre, R_113]).version)

    def test_needs_a_sha256_a_size_and_the_release_download_url(self) -> None:
        no_digest = release("v1.2.2", asset("v1.2.2", digest=""))
        elsewhere = release("v1.2.3", dict(asset("v1.2.3"), browser_download_url="https://example.com/vgca-signer.deb"))
        other_tag = release("v1.2.4", dict(asset("v1.2.4"), browser_download_url=f"{DOWNLOAD}/v1.1.5/vgca-signer.deb"))
        no_size = release("v1.2.5", asset("v1.2.5", size=0))
        other_name = release("v1.2.6", asset("v1.2.6", name="vgca-signer-x.deb"))
        self.assertEqual("1.1.3", recipe.newest_asset([no_digest, elsewhere, other_tag, no_size, other_name,
                                                        R_113]).version)
        with self.assertRaisesRegex(RuntimeError, "sha256"):
            recipe.newest_asset([no_digest, elsewhere, other_tag, no_size, other_name])
        with self.assertRaises(RuntimeError):
            recipe.newest_asset({"message": "API rate limit exceeded"})

    def test_versions_compare_as_numbers(self) -> None:
        r_1110 = release("v1.1.10", asset("v1.1.10"))
        self.assertEqual("1.1.10", recipe.newest_asset([R_115, r_1110]).version)

    def test_the_reviewed_release_when_github_does_not_answer(self) -> None:
        limited = urllib.error.HTTPError(recipe.API_URL, 403, "rate limit exceeded", {}, None)
        with patch.object(recipe, "fetch_releases", side_effect=limited), contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(recipe.PINNED, recipe.choose_asset())
        self.assertEqual(f"{DOWNLOAD}/v1.1.5/vgca-signer.deb", recipe.PINNED.url)
        self.assertEqual(61024342, recipe.PINNED.size)


class FakeResponse(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *_exc) -> None:
        self.close()


class DownloadTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)

    def download(self, body: bytes, sha256: str, size: int) -> Path:
        fake = recipe.Asset("vgca-signer.deb", f"{DOWNLOAD}/v9.9.9/vgca-signer.deb", sha256, size, "9.9.9")
        with patch.object(recipe.urllib.request, "urlopen", return_value=FakeResponse(body)), \
                contextlib.redirect_stdout(io.StringIO()):
            return recipe.download(fake, Path(self.tmp.name))

    def test_a_file_that_matches_is_kept(self) -> None:
        body = b"debian package"
        self.assertEqual(body, self.download(body, hashlib.sha256(body).hexdigest(), len(body)).read_bytes())

    def test_a_file_that_does_not_match_is_deleted(self) -> None:
        body = b"something else"
        with self.assertRaisesRegex(RuntimeError, "does not match"):
            self.download(body, "0" * 64, len(body))
        with self.assertRaisesRegex(RuntimeError, "does not match"):
            self.download(body + b"more", hashlib.sha256(body).hexdigest(), len(body))
        self.assertEqual([], list(Path(self.tmp.name).iterdir()))


class MainTests(unittest.TestCase):
    def run_main(self, action: str, package: str = "vgca-signer") -> tuple[int, list[str], list[list[str]]]:
        calls: list[list[str]] = []

        def fake_run(args, **_kwargs):
            calls.append(args)
            return type("Done", (), {"returncode": 0})()

        out = io.StringIO()
        with tempfile.TemporaryDirectory() as tmp:
            staged = Path(tmp) / "vgca-signer.deb"
            staged.write_bytes(b"deb")
            with patch.object(recipe, "choose_asset", return_value=recipe.PINNED), \
                    patch.object(recipe, "download", return_value=staged), \
                    patch.object(recipe, "package_name", return_value=package), \
                    patch.object(recipe.subprocess, "run", side_effect=fake_run), contextlib.redirect_stdout(out):
                code = recipe.main(["vgca-xeonline", action])
        return code, out.getvalue().splitlines(), calls

    def test_only_the_vgca_signer_package_is_installed(self) -> None:
        code, lines, calls = self.run_main("install", package="something-else")
        self.assertEqual(1, code)
        self.assertEqual("VGCA_XeOnline could not be installed: vgca-signer.deb is not the vgca-signer package", lines[-1])
        self.assertEqual([], calls)

    def test_install_hands_the_checked_deb_and_the_token_daemon_to_apt(self) -> None:
        code, lines, calls = self.run_main("install")
        self.assertEqual(0, code)
        self.assertEqual("VGCA_XeOnline 1.1.5 is installed.", lines[-1])
        install = calls[0]
        self.assertEqual(["apt-get", "install"], [install[0], install[install.index("install")]])
        self.assertTrue(install[install.index("-y") + 1].endswith("vgca-signer.deb"))
        # Linux Mint installs no recommendations, and the token drivers reach the token through pcscd.
        self.assertEqual(["pcscd", "libccid"], install[-2:])

    def test_remove_takes_the_package_away(self) -> None:
        code, lines, calls = self.run_main("remove")
        self.assertEqual(0, code)
        self.assertEqual("VGCA_XeOnline is removed.", lines[-1])
        self.assertEqual(["remove", "-y", "vgca-signer"], calls[0][-3:])

    def test_usage(self) -> None:
        with contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(2, recipe.main(["vgca-xeonline"]))
            self.assertEqual(2, recipe.main(["vgca-xeonline", "purge"]))


if __name__ == "__main__":
    unittest.main()
