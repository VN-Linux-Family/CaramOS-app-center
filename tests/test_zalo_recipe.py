"""The Zalo recipe: which build of VN-Linux-Family/zalo-for-linux it installs, and how it reports a failure."""

from __future__ import annotations

import contextlib
import hashlib
import http.client
import importlib.machinery
import importlib.util
import io
import json
import tempfile
import unittest
import urllib.error
from pathlib import Path
from unittest.mock import patch

RECIPE = Path(__file__).parents[1] / "usr/share/caramos-app-center/recipes/zalo-full"
_loader = importlib.machinery.SourceFileLoader("zalo_full_recipe", str(RECIPE))
recipe = importlib.util.module_from_spec(importlib.util.spec_from_loader(_loader.name, _loader))
_loader.exec_module(recipe)

DOWNLOAD = "https://github.com/VN-Linux-Family/zalo-for-linux/releases/download"


def asset(tag: str, name: str, digest: str = "sha256:" + "4" * 64, size: int = 167109987) -> dict:
    return {"name": name, "size": size, "digest": digest, "browser_download_url": f"{DOWNLOAD}/{tag}/{name}"}


def release(tag: str, *assets: dict, prerelease: bool = False) -> dict:
    return {"tag_name": tag, "draft": False, "prerelease": prerelease, "assets": list(assets)}


# What GitHub listed on 2026-10-18: 26.10.11 has no "-Full-" build any more; every build makes calls natively.
R_26_10_11 = release(
    "26.10.11",
    asset("26.10.11", "Zalo-26.10.11+ZaDark-26.2.1-285ba91-aarch64.AppImage"),
    asset("26.10.11", "Zalo-26.10.11+ZaDark-26.2.1-285ba91-x86_64.AppImage.zsync", size=285828),
    asset("26.10.11", "Zalo-26.10.11+ZaDark-26.2.1-285ba91-x86_64.AppImage",
          "sha256:44316b4441adc4d68375b48092eac0465a35885ec55611f44c7680b93315473b"),
    asset("26.10.11", "Zalo-26.10.11-Original-285ba91-x86_64.AppImage"),
)
R_26_10_10 = release(
    "26.10.10",
    asset("26.10.10", "Zalo-26.10.10+ZaDark-26.2.1-e80931a-Full-x86_64.AppImage", size=280539122),
    asset("26.10.10", "Zalo-26.10.10+ZaDark-26.2.1-e80931a-x86_64.AppImage", size=180385905),
)


class NewestAssetTests(unittest.TestCase):
    def test_takes_the_zadark_x86_64_build_of_the_latest_release(self) -> None:
        found = recipe.newest_asset([R_26_10_11, R_26_10_10])
        self.assertEqual("Zalo-26.10.11+ZaDark-26.2.1-285ba91-x86_64.AppImage", found.name)
        self.assertEqual("26.10.11", found.tag)
        self.assertEqual("44316b4441adc4d68375b48092eac0465a35885ec55611f44c7680b93315473b", found.sha256)
        self.assertEqual(f"{DOWNLOAD}/26.10.11/{found.name}", found.url)
        self.assertEqual(167109987, found.size)

    def test_never_the_old_wine_full_build(self) -> None:
        found = recipe.newest_asset([R_26_10_10])
        self.assertEqual("Zalo-26.10.10+ZaDark-26.2.1-e80931a-x86_64.AppImage", found.name)

    def test_a_release_without_the_build_falls_back_to_an_older_one(self) -> None:
        uploading = release("26.10.12", asset("26.10.12", "Zalo-26.10.12-Original-1234567-x86_64.AppImage"))
        beta = release("26.10.13", asset("26.10.13", "Zalo-26.10.13+ZaDark-26.2.1-7654321-x86_64.AppImage"),
                       prerelease=True)
        self.assertEqual("26.10.11", recipe.newest_asset([beta, uploading, R_26_10_11]).tag)

    def test_needs_a_sha256_and_a_github_download_url(self) -> None:
        no_digest = release("26.10.12", asset("26.10.12", "Zalo-26.10.12+ZaDark-26.2.1-1234567-x86_64.AppImage",
                                              digest=""))
        elsewhere = release("26.10.12", dict(asset("26.10.12", "Zalo-26.10.12+ZaDark-26.2.1-1234567-x86_64.AppImage"),
                                             browser_download_url="https://example.com/Zalo.AppImage"))
        self.assertEqual("26.10.11", recipe.newest_asset([no_digest, elsewhere, R_26_10_11]).tag)
        with self.assertRaisesRegex(RuntimeError, "ZaDark x86_64"):
            recipe.newest_asset([no_digest, elsewhere])
        with self.assertRaises(RuntimeError):
            recipe.newest_asset({"message": "API rate limit exceeded"})


class MainTests(unittest.TestCase):
    def run_main(self, action: str) -> tuple[int, list[str]]:
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = recipe.main(["zalo-full", action])
        return code, out.getvalue().splitlines()

    def test_a_failure_ends_with_one_line_saying_why(self) -> None:
        offline = urllib.error.URLError("[Errno -3] Temporary failure in name resolution")
        with patch.object(recipe, "fetch_releases", side_effect=offline):
            code, lines = self.run_main("install")
        self.assertEqual(1, code)
        self.assertEqual("Zalo could not be installed: <urlopen error [Errno -3] Temporary failure in name resolution>",
                         lines[-1])

    def test_install_records_the_build_with_calls(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            staged = root / "staged"
            staged.write_bytes(b"appimage")
            with patch.multiple(recipe, APPIMAGE=root / "Zalo.AppImage", LAUNCHER=root / "zalo.desktop",
                                STATE_FILE=root / "state/zalo-appimage.json"), \
                    patch.object(recipe, "fetch_releases", return_value=[R_26_10_11]), \
                    patch.object(recipe, "missing_packages", return_value=[]), \
                    patch.object(recipe, "download", return_value=staged):
                code, lines = self.run_main("install")
            self.assertEqual(0, code)
            state = json.loads((root / "state/zalo-appimage.json").read_text(encoding="utf-8"))
            self.assertEqual({"repository": "VN-Linux-Family/zalo-for-linux", "tag": "26.10.11",
                              "asset": "Zalo-26.10.11+ZaDark-26.2.1-285ba91-x86_64.AppImage",
                              "sha256": "44316b4441adc4d68375b48092eac0465a35885ec55611f44c7680b93315473b",
                              "flavour": "full"}, state)
            self.assertEqual(b"appimage", (root / "Zalo.AppImage").read_bytes())
            self.assertIn("Exec=", (root / "zalo.desktop").read_text(encoding="utf-8"))
            self.assertIn("PROGRESS 100", lines)

    def test_installs_the_call_packages_that_are_missing(self) -> None:
        calls = []

        def fake_run(args, **_kwargs):
            calls.append(args)
            return type("Done", (), {"returncode": 0})()

        with patch.object(recipe, "missing_packages", return_value=["libopus0"]), \
                patch.object(recipe.subprocess, "run", side_effect=fake_run), \
                contextlib.redirect_stdout(io.StringIO()):
            recipe.install_call_packages()
        self.assertEqual("update", calls[0][-1])
        self.assertEqual(["install", "-y", "--", "libopus0"], calls[1][-4:])


class FakeResponse(io.BytesIO):
    """An answer of GitHub: its status and headers, its body, and maybe a reset after the body."""

    def __init__(self, content: bytes, *, status: int = 200, reset: bool = False, **headers: str) -> None:
        super().__init__(content)
        self.status = status
        self.reset = reset
        self.headers = http.client.HTTPMessage()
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


BUILD = bytes(range(256)) * 40
ETAG = '"0x8DF55455BB079B9"'
BUILD_ASSET = recipe.Asset("Zalo-26.12.10+ZaDark-26.3-0eca4b2-x86_64.AppImage",
                           f"{DOWNLOAD}/26.12.10/Zalo-26.12.10+ZaDark-26.3-0eca4b2-x86_64.AppImage",
                           hashlib.sha256(BUILD).hexdigest(), len(BUILD), "26.12.10")


class DownloadTests(unittest.TestCase):
    """The real `download` over a fake urlopen: no test here can reach the network (ticket H-1267: an update over
    Wi-Fi that dropped in the middle said the build did not match its sha256)."""

    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        for target, value in ((recipe, {"APPIMAGE": self.root / "Zalo.AppImage"}),
                              (recipe.time, {"sleep": lambda _seconds: None})):
            patcher = patch.multiple(target, **value)
            patcher.start()
            self.addCleanup(patcher.stop)

    def run_download(self, server: Server, asset: recipe.Asset = BUILD_ASSET) -> Path:
        def refuse(*args, **kwargs):
            raise AssertionError("network")
        out = io.StringIO()
        with patch.object(recipe.urllib.request, "urlopen", server), patch("socket.socket", refuse), \
                contextlib.redirect_stdout(out):
            try:
                return recipe.download(asset)
            finally:
                self.said = out.getvalue().splitlines()

    def leftovers(self) -> list[str]:
        return sorted(path.name for path in self.root.iterdir())

    def test_a_whole_download_is_checked_and_kept(self) -> None:
        server = Server(lambda: FakeResponse(BUILD, ETag=ETAG))
        staged = self.run_download(server)
        self.assertEqual(BUILD, staged.read_bytes())
        self.assertEqual(0o755, staged.stat().st_mode & 0o777)
        self.assertEqual(1, len(server.requests))
        self.assertFalse(any(line.startswith("Download interrupted") for line in self.said))

    def test_a_cut_download_goes_on_from_where_it_stopped(self) -> None:
        cut = 3000
        server = Server(FakeResponse(BUILD[:cut], reset=True, ETag=ETAG),
                        FakeResponse(BUILD[cut:], status=206, Content_Range=f"bytes {cut}-{len(BUILD) - 1}/{len(BUILD)}"))
        staged = self.run_download(server)
        self.assertEqual(BUILD, staged.read_bytes())
        self.assertIsNone(server.requests[0].get_header("Range"))
        self.assertEqual((f"bytes={cut}-", ETAG), (server.requests[1].get_header("Range"),
                                                  server.requests[1].get_header("If-range")))
        self.assertIn("Download interrupted, trying again (2 of 5)", self.said)

    def test_a_connection_that_ends_early_without_an_error_goes_on_too(self) -> None:
        # urllib reads a dropped connection as the end of the body: only the size GitHub gave tells it apart.
        server = Server(FakeResponse(BUILD[:100], ETag=ETAG),
                        FakeResponse(BUILD[100:], status=206, Content_Range=f"bytes 100-{len(BUILD) - 1}/{len(BUILD)}"))
        self.assertEqual(BUILD, self.run_download(server).read_bytes())
        self.assertEqual(2, len(server.requests))

    def test_a_server_that_ignores_the_range_sends_it_all_again_and_the_download_starts_over(self) -> None:
        server = Server(FakeResponse(BUILD[:500], reset=True, ETag=ETAG), FakeResponse(BUILD, ETag=ETAG))
        self.assertEqual(BUILD, self.run_download(server).read_bytes())  # not the first 500 bytes twice
        self.assertEqual("bytes=500-", server.requests[1].get_header("Range"))

    def test_a_part_that_starts_somewhere_else_is_refused(self) -> None:
        server = Server(FakeResponse(BUILD[:500], reset=True, ETag=ETAG),
                        FakeResponse(BUILD, status=206, Content_Range=f"bytes 0-{len(BUILD) - 1}/{len(BUILD)}"))
        with self.assertRaisesRegex(RuntimeError, "wrong part"):
            self.run_download(server)
        self.assertEqual([], self.leftovers())

    def test_a_download_that_stops_early_every_time_says_so_and_leaves_nothing(self) -> None:
        server = Server(lambda: FakeResponse(BUILD[:2048], ETag=ETAG))
        with self.assertRaisesRegex(RuntimeError, "^the download stopped early"):
            self.run_download(server)
        self.assertEqual(recipe.ATTEMPTS, len(server.requests))
        self.assertIn("Download interrupted, trying again (5 of 5)", self.said)
        self.assertEqual([], self.leftovers())

    def test_a_whole_file_with_another_sha256_is_refused(self) -> None:
        other = recipe.Asset(BUILD_ASSET.name, BUILD_ASSET.url, "0" * 64, len(BUILD), "26.12.10")
        with self.assertRaisesRegex(RuntimeError, "does not match the sha256 GitHub published"):
            self.run_download(Server(lambda: FakeResponse(BUILD, ETag=ETAG)), other)
        self.assertEqual([], self.leftovers())

    def test_a_file_longer_than_github_said_is_refused(self) -> None:
        with self.assertRaisesRegex(RuntimeError, "longer than GitHub said"):
            self.run_download(Server(lambda: FakeResponse(BUILD + b"x", ETag=ETAG)))
        self.assertEqual([], self.leftovers())

    def test_an_error_on_every_attempt_ends_with_one_line_saying_why(self) -> None:
        server = Server(http.client.IncompleteRead(b"", 10))
        out = io.StringIO()
        with patch.object(recipe, "fetch_releases", return_value=[R_26_10_11]), \
                patch.object(recipe, "missing_packages", return_value=[]), \
                patch.object(recipe.urllib.request, "urlopen", server), contextlib.redirect_stdout(out):
            code = recipe.main(["zalo-full", "install"])
        self.assertEqual(1, code)
        self.assertEqual(recipe.ATTEMPTS, len(server.requests))
        self.assertTrue(out.getvalue().splitlines()[-1].startswith("Zalo could not be installed: IncompleteRead"))
        self.assertEqual([], self.leftovers())


if __name__ == "__main__":
    unittest.main()
