"""What the shell recipes ask of apt, with fake commands: nothing is installed and nothing downloaded."""

from __future__ import annotations

import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from xml.etree import ElementTree

RECIPES = Path(__file__).resolve().parents[1] / "usr/share/caramos-app-center/recipes"


class ShellRecipeTests(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.bin = self.root / "bin"
        self.bin.mkdir()
        self.note = self.root / "state/zoom-brought-ibus"
        self.ibus = self.root / "ibus-is-here"
        common = (RECIPES / "lib/common.sh").read_text(encoding="utf-8")
        common = common.replace("export PATH=", f"export PATH={self.bin}:")
        self.sources = self.root / "sources.list.d"
        self.sources.mkdir()
        common = common.replace("APT_SOURCES=/etc/apt/sources.list.d", f"APT_SOURCES={self.sources}")
        self.font, self.names = self.root / "Times_New_Roman.ttf", self.root / "names.conf"
        common = common.replace("/usr/share/fonts/truetype/msttcorefonts/Times_New_Roman.ttf", str(self.font))
        common = common.replace("/etc/fonts/conf.d/09-caramos-wps-font-names.conf", str(self.names))
        common += f'\ndownload() {{ : > "$2"; echo "$1" > {self.root}/download; }}'
        common += '\n\ncheck_deb() { :; }\ncheck_sha256() { :; }\n'
        (self.root / "common.sh").write_text(common, encoding="utf-8")
        self.simulation("", "")
        self.command("apt-get", f'case "$*" in *"-s autoremove"*) cat {self.root}/unused; exit;; '
                                f'*"-s remove ubuntu-"*) cat {self.root}/going; exit;; esac\n'
                                f'echo "$*" >> {self.root}/apt\ncase "$*" in *"-s remove ibus"*) cat {self.root}/plan;; '
                                f'*" /"*zoom.deb*) touch {self.ibus};; esac')
        self.command("dpkg-query", f"[ ! -e {self.ibus} ] || printf installed")
        self.command("fc-cache", "true")
        self.command("debconf-set-selections", "cat > /dev/null")
        self.command("apt-mark", f"cat {self.root}/auto")
        (self.root / "plan").write_text("Remv ibus-gtk4 [1.5]\nRemv ibus [1.5]\n", encoding="utf-8")
        (self.root / "auto").write_text("ibus\n", encoding="utf-8")

    def simulation(self, unused: str, going: str) -> None:
        """What apt-get -s autoremove, and -s remove of what WPS brought along, would remove."""

        for name, packages in (("unused", unused), ("going", going)):
            (self.root / name).write_text("".join(f"Remv {package} [1]\n" for package in packages.split()), encoding="utf-8")

    def command(self, name: str, does: str) -> None:
        (self.bin / name).write_text(f"#!/bin/sh\n{does}\n", encoding="utf-8")
        (self.bin / name).chmod(0o755)

    def run_recipe(self, name: str, action: str) -> list[str]:
        """The apt-get runs, without their options for dpkg."""

        source = (RECIPES / name).read_text(encoding="utf-8")
        source = source.replace("/usr/share/caramos-app-center/recipes/lib/common.sh", str(self.root / "common.sh"))
        source = source.replace("/var/lib/caramos-app-center/zoom-brought-ibus", str(self.note))
        source = source.replace("rm -rf /opt/", "true /opt/")
        (self.root / "apt").write_text("", encoding="utf-8")
        done = subprocess.run(["bash", "-c", source, name, action], capture_output=True, text=True, check=False,
                              env={**os.environ, "HOME": str(self.root)})
        self.assertEqual(0, done.returncode, done.stderr)
        runs = (self.root / "apt").read_text(encoding="utf-8").splitlines()
        return [" ".join(w for w in run.split() if w != "-o" and "::" not in w) for run in runs]

    def test_chrome_and_edge_take_their_repository_along(self) -> None:
        for recipe, package in (("google-chrome", "google-chrome-stable"), ("microsoft-edge", "microsoft-edge-stable")):
            (self.sources / f"{recipe}.sources").write_text(f"Signed-By: /usr/share/keyrings/{recipe}.gpg\n", encoding="utf-8")
            self.assertEqual([f"purge -y {package}"], self.run_recipe(recipe, "remove"))
            # A source somebody wrote by hand with the same key: without the key apt-get update would fail.
            (self.sources / "mine.list").write_text(f"deb [signed-by=/usr/share/keyrings/{recipe}.gpg] https://x stable main\n",
                                                    encoding="utf-8")
            self.assertEqual([f"remove -y {package}"], self.run_recipe(recipe, "remove"))

    def test_wps_comes_without_what_it_only_recommends(self) -> None:
        (run,) = self.run_recipe("wps-office", "install")
        self.assertRegex(run, r"^install -y --no-install-recommends /\S+/wps-office\.deb$")

    def test_wps_in_english_and_the_chinese_one_stays_where_it_is(self) -> None:
        for status, edition in (("exit 1", "11.1.0.11723.XA"), ("printf 'config-files 12.1.2.25882.AK.preread.sw'", "11.1.0.11723.XA"),
                                ("printf 'installed 11.1.0.11723.XA'", "11.1.0.11723.XA"),
                                ("printf 'installed 12.1.2.25882.AK.preread.sw'", "12.1.2.25882.AK")):
            with self.subTest(status):
                self.command("dpkg-query", status)
                self.run_recipe("wps-office", "install")
                self.assertIn(f"/wps-office_{edition}", (self.root / "download").read_text(encoding="utf-8"))

    def test_what_wps_of_1_4_6_brought_goes_only_when_nothing_uses_it(self) -> None:
        upgrader = "ubuntu-release-upgrader-core"
        for unused, going, gone in ((f"{upgrader} old-kernel", upgrader, True), ("old-kernel", "", False), ("", "", False),
                                    (upgrader, f"{upgrader} mint-meta", False)):
            with self.subTest(unused=unused, going=going):
                self.simulation(unused, going)
                runs = self.run_recipe("wps-office", "remove")
                self.assertEqual(gone, f"remove -y {upgrader}" in runs, runs)
                self.assertFalse(any("old-kernel" in run for run in runs), runs)

    def test_microsofts_fonts_stay_where_somebody_has_them(self) -> None:
        """The package without its fonts goes with WPS; removing it deletes the fonts where the licence was accepted."""

        self.command("apt-get", f'case "$*" in *"-s autoremove"*) cat {self.root}/unused; exit;; '
                                f'*"-s remove ttf-"*) cat {self.root}/going; exit;; esac\necho "$*" >> {self.root}/apt')
        self.simulation("ttf-mscorefonts-installer", "ttf-mscorefonts-installer")
        self.assertIn("remove -y ttf-mscorefonts-installer", self.run_recipe("wps-office", "remove"))
        self.font.touch()
        self.assertEqual(["remove -y wps-office"], self.run_recipe("wps-office", "remove"))

    def test_wps_finds_fonts_under_the_names_it_looks_for(self) -> None:
        def names() -> list[str]:
            strings = [node.text for node in ElementTree.parse(self.names).getroot().iter("string")]
            return [f"{old}={new}" for old, new in zip(strings[::2], strings[1::2])]

        self.command("dpkg-query", "printf installed")
        self.run_recipe("wps-office", "install")
        self.assertEqual(["Carlito=Calibri", "Liberation Serif=Times New Roman", "Liberation Sans=Arial",
                          "Liberation Mono=Courier New"], names())
        self.font.touch()   # Microsoft's own fonts come first
        self.run_recipe("ms-fonts", "install")
        self.assertEqual(["Carlito=Calibri"], names())
        self.command("dpkg-query", "exit 1")
        self.run_recipe("wps-office", "remove")
        self.assertFalse(self.names.exists())

    def test_the_fonts_come_also_when_their_package_is_there_without_them(self) -> None:
        font = self.font
        for name, does, runs in (("empty package", f'case "$*" in *--reinstall*) touch {font};; esac', 2),
                                 ("new", f"touch {font}", 1)):
            with self.subTest(name):
                font.unlink(missing_ok=True)
                self.command("apt-get", f'echo "$*" >> {self.root}/apt\n{does}')
                self.assertEqual(["install -y ttf-mscorefonts-installer", "install -y --reinstall ttf-mscorefonts-installer"][:runs],
                                 self.run_recipe("ms-fonts", "install"))

    def test_an_ibus_that_came_with_zoom_goes_with_it(self) -> None:
        self.run_recipe("zoom", "install")
        self.assertTrue(self.note.exists())
        self.assertEqual(["remove -y zoom", "-s remove ibus", "remove -y ibus"], self.run_recipe("zoom", "remove"))
        self.assertFalse(self.note.exists())

    def test_an_ibus_that_was_there_stays(self) -> None:
        self.ibus.touch()
        self.run_recipe("zoom", "install")
        self.assertFalse(self.note.exists())
        self.assertEqual(["remove -y zoom"], self.run_recipe("zoom", "remove"))

    def test_an_ibus_something_else_uses_stays(self) -> None:
        for name, text in (("plan", "Remv ibus [1.5]\nRemv another-app [1]\n"),
                           ("plan", "Remv ibus-unikey [0.7]\nRemv ibus [1.5]\n"), ("auto", "")):
            with self.subTest(name, text=text):
                self.setUp()
                self.ibus.unlink(missing_ok=True)
                self.run_recipe("zoom", "install")
                (self.root / name).write_text(text, encoding="utf-8")
                self.assertNotIn("remove -y ibus", self.run_recipe("zoom", "remove"))


if __name__ == "__main__":
    unittest.main()
