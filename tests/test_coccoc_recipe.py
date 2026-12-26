"""The Cốc Cốc recipe: Cốc Cốc's repository with Cốc Cốc's key only."""

from __future__ import annotations

import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).parents[1]
RECIPES = ROOT / "usr/share/caramos-app-center/recipes"
# https://browser-linux.coccoc.com/deb/public.gpg on 2026-12-26.
KEY = (ROOT / "tests/data/coccoc-public.gpg.asc").read_bytes()
OTHER_KEY = (ROOT / "keys/caramos-app-center-release.asc").read_bytes()


@unittest.skipUnless(shutil.which("gpg"), "needs gpg")
class InstallTests(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.keyring, self.sources = self.root / "coccoc.gpg", self.root / "coccoc.list"
        common = (RECIPES / "lib/common.sh").read_text(encoding="utf-8")
        (self.root / "common.sh").write_text(common.replace("export PATH=", f"export PATH={self.root}/bin:"), encoding="utf-8")
        recipe = (RECIPES / "coccoc").read_text(encoding="utf-8")
        for path, own in (("/usr/share/caramos-app-center/recipes/lib/common.sh", self.root / "common.sh"),
                          ("/usr/share/keyrings/coccoc-browser.gpg", self.keyring),
                          ("/etc/apt/sources.list.d/coccoc-browser.list", self.sources)):
            self.assertIn(path, recipe)
            recipe = recipe.replace(path, str(own))
        (self.root / "coccoc").write_text(recipe, encoding="utf-8")
        (self.root / "bin").mkdir()
        for name, does in (("curl", f'while [ "$1" != -o ]; do shift; done; cat {self.root}/key > "$2"'),
                           ("apt-get", f'echo "$*" >> {self.root}/apt')):
            (self.root / "bin" / name).write_text(f"#!/bin/sh\n{does}\n", encoding="utf-8")
            (self.root / "bin" / name).chmod(0o755)

    def install(self, key: bytes) -> subprocess.CompletedProcess[str]:
        (self.root / "key").write_bytes(key)
        return subprocess.run(["bash", str(self.root / "coccoc"), "install"], capture_output=True, text=True, check=False,
                              env={**os.environ, "HOME": str(self.root)})

    def test_with_coccocs_key(self) -> None:
        done = self.install(KEY)
        self.assertEqual(0, done.returncode, done.stderr)
        self.assertIn(f"signed-by={self.keyring}]", self.sources.read_text(encoding="utf-8"))
        self.assertEqual(0o644, self.keyring.stat().st_mode & 0o777)
        self.assertIn("install -y coccoc-browser-stable", (self.root / "apt").read_text(encoding="utf-8"))

    def test_another_key_or_one_more_ends_it_before_apt(self) -> None:
        for key in (OTHER_KEY, KEY + b"\n" + OTHER_KEY, b"<html>Moved</html>"):
            with self.subTest(key=key[:20]):
                self.assertNotEqual(0, self.install(key).returncode)
                self.assertEqual([False] * 3, [(self.root / name).exists() for name in ("coccoc.gpg", "coccoc.list", "apt")])


if __name__ == "__main__":
    unittest.main()
