"""Dropbox in the menu (usr/lib/caramos-app-center/caramos-dropbox): a click always shows something. Dropbox has no
window, and its own entry (`dropbox start -i`) only prints a line while it runs (H-1291)."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).parents[1]
PROGRAM = ROOT / "usr/lib/caramos-app-center/caramos-dropbox"
LINK = "https://www.dropbox.com/cli_link_nonce?nonce=abc123"


class DropboxLauncherTests(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name) / "home"
        self.bin = Path(tmp.name) / "bin"
        self.log = Path(tmp.name) / "log"
        self.said = Path(tmp.name) / "said"   # what `dropbox start` prints
        for path in (self.home / ".dropbox", self.bin):
            path.mkdir(parents=True)
        self.said.write_text("Dropbox is already running!\n")
        self.program("dropbox", f'cat "{self.said}"')
        self.program("xdg-open", "")

    def program(self, name: str, then: str) -> None:
        path = self.bin / name
        path.write_text(f'#!/bin/sh\necho "{name} $*" >> "{self.log}"\n{then}\n')
        path.chmod(0o755)

    def running(self) -> None:
        # The daemon as Dropbox's own program knows it: the pid file, and "dropbox" in the command line.
        daemon = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)", "dropbox"])
        self.addCleanup(daemon.wait)
        self.addCleanup(daemon.kill)
        (self.home / ".dropbox/dropbox.pid").write_text(str(daemon.pid))

    def signed_in(self, **accounts: str) -> None:
        for path in accounts.values():
            Path(path).mkdir(parents=True, exist_ok=True)
        (self.home / ".dropbox/info.json").write_text(json.dumps({k: {"path": v} for k, v in accounts.items()}))

    def click(self, *expected: str, entry: str = "/usr/local/share/applications/dropbox.desktop") -> None:
        env = {**os.environ, "HOME": str(self.home), "PATH": f"{self.bin}:/usr/bin:/bin"}
        subprocess.run([str(PROGRAM), *([entry] if entry else [])], env=env, check=True, timeout=30, stdout=subprocess.DEVNULL)
        for _ in range(50):   # a Dropbox started beside the folder writes its line when it gets there
            lines = self.log.read_text().splitlines() if self.log.exists() else []
            if len(lines) >= len(expected):
                break
            time.sleep(0.1)
        self.assertEqual(sorted(expected), sorted(lines))

    def test_the_first_click_installs_and_signs_in_as_before(self) -> None:
        self.click("dropbox start -i")

    def test_signed_in_and_running_it_opens_the_folder(self) -> None:
        folder = str(self.home / "Dropbox của tôi")
        self.signed_in(personal=folder)
        self.running()
        self.click("dropbox start", f"xdg-open {folder}")

    def test_signed_in_and_quit_it_starts_and_opens_the_folder(self) -> None:
        folder = str(self.home / "Dropbox (Trường)")
        self.signed_in(business=folder)
        self.click("dropbox start -i", f"xdg-open {folder}")

    def test_the_start_at_login_opens_nothing(self) -> None:
        # Dropbox copies the menu entry it finds to ~/.config/autostart, word for word (seen in a virtual machine, 24/12).
        self.signed_in(personal=str(self.home / "Dropbox"))
        self.click("dropbox start -i", entry=str(self.home / ".config/autostart/dropbox.desktop"))
        self.log.unlink()
        self.running()
        self.click("dropbox start -i", entry=f"file://{self.home}/.config/autostart/dropbox.desktop")

    def test_a_menu_that_does_not_say_which_entry_it_opened(self) -> None:
        folder = str(self.home / "Dropbox")
        self.signed_in(personal=folder)
        self.click("dropbox start -i", f"xdg-open {folder}", entry="")

    def test_running_without_an_account_it_opens_the_sign_in_page(self) -> None:
        self.said.write_text(f"To link this computer to a Dropbox account, visit the following url:\n{LINK}\n")
        self.signed_in(personal=str(self.home / "Dropbox"))   # of the account that signed out
        self.running()
        self.click("dropbox start", f"xdg-open {LINK}")

    def test_only_an_address_of_dropbox_is_opened(self) -> None:
        self.said.write_text("visit the following url:\nhttps://www.dropbox.com.example/x\nfile:///etc/passwd\n")
        self.running()
        self.click("dropbox start")

    def test_a_folder_that_is_gone_or_a_broken_file_is_no_account(self) -> None:
        for text in ('{"personal": {"path": "/nonexistent/Dropbox"}}', '{"personal": 3}', "[]", "{", ""):
            with self.subTest(text=text):
                self.log.unlink(missing_ok=True)
                (self.home / ".dropbox/info.json").write_text(text)
                self.click("dropbox start -i")

    def test_an_old_pid_file_is_not_a_running_dropbox(self) -> None:
        other = subprocess.Popen(["sleep", "60"])
        self.addCleanup(other.wait)
        self.addCleanup(other.kill)
        (self.home / ".dropbox/dropbox.pid").write_text(str(other.pid))
        self.click("dropbox start -i")


if __name__ == "__main__":
    unittest.main()
