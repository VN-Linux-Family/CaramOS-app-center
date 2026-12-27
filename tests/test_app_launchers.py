"""Which menu launcher opens a catalog app before the scan of the computer knows it (app_launchers.py)."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from caramos_app_center import app_launchers
from caramos_app_center.catalog import load_catalog

ROOT = Path(__file__).resolve().parents[1]
DATA = ROOT / "usr/share/caramos-app-center"
CATALOG = load_catalog(DATA / "catalog.json", DATA / "recipes")


class CandidateTests(unittest.TestCase):
    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.info = Path(folder.name)
        (self.info / "code.list").write_text("/usr\n/usr/share/applications/code.desktop\n"
                                             "/usr/share/applications/code-url-handler.desktop\n/usr/bin/code\n")
        (self.info / "vlc:amd64.list").write_text("/usr/share/applications/vlc.desktop\n")

    def candidates(self, app_id: str) -> list[str]:
        return app_launchers.candidates(CATALOG.apps[app_id], arch="amd64", info_dir=self.info)

    def test_each_kind(self) -> None:
        self.assertEqual(["caramos-vscode.desktop", "code.desktop", "code-url-handler.desktop"], self.candidates("vscode"))
        self.assertEqual(["vlc.desktop"], self.candidates("vlc"))
        self.assertEqual(["org.telegram.desktop.desktop"], self.candidates("telegram"))
        self.assertEqual(["com.notion.app.desktop.notion.desktop", "caramos-notion.desktop"], self.candidates("notion"))
        self.assertEqual(["caramos-seafile.desktop"], self.candidates("seafile"))
        web = next(app for app in CATALOG.apps.values() if app.method == "web")
        self.assertEqual([f"caramos-web-{web.id}.desktop"], self.candidates(web.id))

    def test_the_entries_wps_copies_into_the_menu_itself(self) -> None:
        folder = "/opt/kingsoft/wps-office/desktops"
        (self.info / "wps-office.list").write_text("".join(f"{folder}/wps-office-{name}.desktop\n"
                                                           for name in ("et", "prometheus", "wps")))
        self.assertEqual(["wps-office-prometheus.desktop", "wps-office-et.desktop", "wps-office-wps.desktop"],
                         self.candidates("wps-office")[-3:])


class NotifyOpenTests(unittest.TestCase):
    """The notification of an install made with the window closed: Open, from a process of its own."""

    def test_open_opens_the_app_and_closing_it_does_nothing(self) -> None:
        import subprocess
        from unittest.mock import patch

        from caramos_app_center import notify_open

        for clicked, opened in (("open\n", ["telegram.desktop"]), ("", [])):
            asked, started = [], []

            def run(args, **_kwargs):
                asked.append(args)
                return subprocess.CompletedProcess(args, 0, clicked, "")

            with patch.object(notify_open.shutil, "which", lambda _tool: "/usr/bin/notify-send"):
                self.assertEqual(0, notify_open.main(["CaramOS App Center", "Telegram is installed", "telegram.desktop"],
                                                     run=run, opener=started.append))
            self.assertEqual(opened, started)
            self.assertIn("--wait", asked[0])
            self.assertEqual(["CaramOS App Center", "Telegram is installed"], asked[0][-2:])
            self.assertTrue(any(a.startswith("open=") for a in asked[0]))
            # Round 2: Xfce's daemon hid it after 5 s; it takes the program's time.
            self.assertEqual("60000", asked[0][asked[0].index("--expire-time") + 1])
        self.assertEqual(2, notify_open.main([]))


if __name__ == "__main__":
    unittest.main()
