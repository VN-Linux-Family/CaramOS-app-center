"""caramos_app_center.session_env: the apps the App Center opens get the session's GSK_RENDERER and GDK_DEBUG, not the
values the App Center set for itself (renderer.py, gl_off.py)."""

from __future__ import annotations

import os
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

import gi

gi.require_version("Gio", "2.0")
from gi.repository import Gio  # noqa: E402

from caramos_app_center import gl_off, session_env  # noqa: E402

ROOT = Path(__file__).parents[1]
PACKAGE = ROOT / "usr/lib/python3/dist-packages/caramos_app_center"


class SessionEnvTests(unittest.TestCase):
    def setUp(self) -> None:
        session_env.forget()
        self.addCleanup(session_env.forget)

    def test_nothing_remembered_changes_nothing(self) -> None:
        self.assertEqual({}, session_env.changes({"GSK_RENDERER": "cairo"}))
        self.assertEqual({"GSK_RENDERER": "cairo", "A": "1"}, session_env.environ({"GSK_RENDERER": "cairo", "A": "1"}))

    def test_the_app_center_s_own_cairo_does_not_reach_the_apps(self) -> None:
        environ = {"PATH": "/usr/bin", "GDK_DEBUG": "no-portals"}
        session_env.remember(environ)
        environ.update(GSK_RENDERER="cairo", GDK_DEBUG="no-portals,gl-disable")   # renderer.apply(), gl_off
        self.assertEqual({"GSK_RENDERER": None, "GDK_DEBUG": "no-portals"}, session_env.changes(environ))
        self.assertEqual({"PATH": "/usr/bin", "GDK_DEBUG": "no-portals"}, session_env.environ(environ))

    def test_what_switches_opengl_off_does_not_reach_the_apps(self) -> None:
        """Every variable of gl_off.py, with GTK 4.14's name and with that of GTK 4.22."""

        environ = {"GSK_RENDERER": "cairo", "GDK_DISABLE": "vulkan"}
        session_env.remember(environ)
        with gl_off.while_gtk_opens(environ):
            self.assertEqual("vulkan,gl", environ["GDK_DISABLE"])
            self.assertEqual({"GSK_RENDERER": "cairo", "GDK_DISABLE": "vulkan"}, session_env.environ(environ))
        self.assertLessEqual(set(gl_off.SWITCHES), set(session_env.OWN))

    def test_a_session_that_draws_with_cairo_keeps_it(self) -> None:
        """CaramOS's session on a computer without a graphics card driver (90caramos-gtk4-renderer)."""

        environ = {"GSK_RENDERER": "cairo", "CARAMOS_GSK_RENDERER": "cairo"}
        session_env.remember(environ)
        self.assertEqual({}, session_env.changes(environ))
        self.assertEqual(environ, session_env.environ(environ))

    def test_the_first_values_count(self) -> None:
        session_env.remember({})
        session_env.remember({"GSK_RENDERER": "cairo"})
        self.assertEqual({"GSK_RENDERER": None}, session_env.changes({"GSK_RENDERER": "cairo"}))

    def test_a_launch_context_carries_the_session_s_values(self) -> None:
        with patch.dict(os.environ, {"GSK_RENDERER": "cairo"}):
            session_env.remember({"GDK_DEBUG": "events"})
            context = session_env.launch_context(Gio.AppLaunchContext())
            environment = context.get_environment()
        self.assertNotIn("GSK_RENDERER", [line.split("=")[0] for line in environment])
        self.assertIn("GDK_DEBUG=events", environment)

    def test_an_app_started_with_it_gets_the_session_s_environment(self) -> None:
        """Through GIO, as the App Center's Open starts an app."""

        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "seen"
            desktop = Path(tmp) / "probe.desktop"
            desktop.write_text("[Desktop Entry]\nType=Application\nName=Probe\n"
                               f"Exec=sh -c 'printf %s \"${{GSK_RENDERER-unset}}\" > {out}'\n", encoding="utf-8")
            info = Gio.DesktopAppInfo.new_from_filename(str(desktop))
            with patch.dict(os.environ, {"GSK_RENDERER": "cairo"}):
                os.environ.pop("GSK_RENDERER")
                session_env.remember()
                os.environ["GSK_RENDERER"] = "cairo"   # renderer.apply()
                self.assertTrue(info.launch([], session_env.launch_context(Gio.AppLaunchContext())))
            deadline = time.monotonic() + 10
            while not (out.exists() and out.read_text()) and time.monotonic() < deadline:
                time.sleep(0.05)
            self.assertEqual("unset", out.read_text())


class WiringTests(unittest.TestCase):
    def test_remembered_before_the_app_center_changes_anything(self) -> None:
        source = (PACKAGE / "ui/app.py").read_text(encoding="utf-8")
        self.assertLess(source.index("session_env.remember()"), source.index("renderer.apply()"))
        self.assertLess(source.index("session_env.remember()"), source.index("gl_off.while_gtk_opens("))

    def test_open_and_the_notification_s_open_use_it(self) -> None:
        source = (PACKAGE / "ui/window.py").read_text(encoding="utf-8")
        launch = source[source.index("    def _launch("):source.index("    def _watch_launch(")]
        self.assertEqual(2, launch.count("session_env.launch_context(Gio.AppLaunchContext())"))
        self.assertIn("launch_uris_as_manager_with_fds(\n                        [], context,", launch)
        self.assertNotIn("launch([], None)", launch)
        notify = source[source.index("    def _notify_with_open("):source.index("    def _finish_hidden_job(")]
        self.assertIn("env=session_env.environ()", notify)


if __name__ == "__main__":
    unittest.main()
