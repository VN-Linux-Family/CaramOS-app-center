"""caramos_app_center.gl_off: with cairo, GTK opens the display without OpenGL (no Mesa, no LLVM in memory), and the
programs the App Center starts later get the environment as it was."""

from __future__ import annotations

import os
import subprocess
import sys
import textwrap
import unittest
from pathlib import Path

import display_lock  # noqa: F401 - one test run at a time on this X server (display_lock.py)
from caramos_app_center import gl_off

ROOT = Path(__file__).parents[1]
PACKAGE = ROOT / "usr/lib/python3/dist-packages"


class WhileGtkOpensTests(unittest.TestCase):
    def test_cairo_turns_opengl_off_only_inside(self) -> None:
        environ = {"GSK_RENDERER": "cairo"}
        with gl_off.while_gtk_opens(environ):
            self.assertEqual("gl-disable", environ["GDK_DEBUG"])
        self.assertEqual({"GSK_RENDERER": "cairo"}, environ)

    def test_the_users_own_flags_stay(self) -> None:
        environ = {"GSK_RENDERER": "cairo", "GDK_DEBUG": "no-portals"}
        with gl_off.while_gtk_opens(environ):
            self.assertEqual("no-portals,gl-disable", environ["GDK_DEBUG"])
        self.assertEqual("no-portals", environ["GDK_DEBUG"])
        environ["GDK_DEBUG"] = "gl-disable"
        with gl_off.while_gtk_opens(environ):
            self.assertEqual("gl-disable", environ["GDK_DEBUG"])
        self.assertEqual("gl-disable", environ["GDK_DEBUG"])

    def test_opengl_stays_with_other_renderers(self) -> None:
        for environ in ({}, {"GSK_RENDERER": "ngl"}, {"GSK_RENDERER": "vulkan", "GDK_DEBUG": "events"}):
            with self.subTest(environ=environ):
                before = dict(environ)
                with gl_off.while_gtk_opens(environ):
                    self.assertEqual(before, environ)
                self.assertEqual(before, environ)

    def test_the_window_opens_gtk_inside(self) -> None:
        source = (PACKAGE / "caramos_app_center/ui/app.py").read_text(encoding="utf-8")
        main = source[source.index("def main("):]
        opening = main.index("gl_off.while_gtk_opens(os.environ)")
        self.assertLess(main.index("renderer.apply()"), opening)
        self.assertLess(opening, main.index("from gi.repository import Adw, Gio, GLib, Gtk"))
        self.assertLess(main.index("from gi.repository import Adw, Gio, GLib, Gtk"), main.index("from .window import"))


GTK_CHECK = textwrap.dedent("""
    import os, sys
    os.environ["GSK_RENDERER"] = "cairo"
    from caramos_app_center import gl_off
    with gl_off.while_gtk_opens(os.environ):
        import gi
        gi.require_version("Gtk", "4.0")
        from gi.repository import Gtk
    if not Gtk.init_check():
        print("no-display")
        sys.exit(0)
    window = Gtk.Window()
    window.present()
    context = gi.repository.GLib.MainContext.default()
    for _ in range(50):
        context.iteration(False)
    maps = open("/proc/self/maps").read()
    print("gallium" if ("libgallium" in maps or "libLLVM" in maps) else "no-gl", os.environ.get("GDK_DEBUG", "unset"))
""")


@unittest.skipUnless(os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY"), "no display")
class OpenedDisplayTests(unittest.TestCase):
    def test_no_mesa_and_no_llvm_in_memory(self) -> None:
        env = {k: v for k, v in os.environ.items() if k not in ("GDK_DEBUG", "GSK_RENDERER")}
        env["PYTHONPATH"] = os.pathsep.join([str(PACKAGE), env.get("PYTHONPATH", "")])
        done = subprocess.run([sys.executable, "-c", GTK_CHECK], env=env, capture_output=True, text=True, timeout=60)
        if "Namespace Gtk not available" in done.stderr or "no-display" in done.stdout:
            self.skipTest("no GTK 4 here")
        self.assertEqual("no-gl unset", done.stdout.strip().splitlines()[-1], done.stderr)


if __name__ == "__main__":
    unittest.main()
