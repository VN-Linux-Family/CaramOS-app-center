"""caramos_app_center.renderer: cairo on every computer unless the user chose a renderer (as caramos-ota's
caramos_ota/gtk_renderer.py does for its own programs); opengl_costly() keeps the old rule for WebKit."""

from __future__ import annotations

import unittest
from pathlib import Path
from unittest import mock

from caramos_app_center import renderer

ROOT = Path(__file__).parents[1]
GIB = 1024 * 1024
CARAMOS_OTA_COPY = ROOT.parent / "caramos-ota/usr/lib/python3/dist-packages/caramos_ota/gtk_renderer.py"


def code(path: Path) -> str:
    """The module without its docstring."""

    text = path.read_text(encoding="utf-8")
    return text[text.index('"""', 3) + 3:]


class RendererTests(unittest.TestCase):
    def test_choice(self) -> None:
        self.assertEqual("cairo", renderer.renderer({}))
        self.assertEqual("cairo", renderer.renderer({"GSK_RENDERER": ""}))
        self.assertIsNone(renderer.renderer({"GSK_RENDERER": "ngl"}))     # the user's choice stays
        self.assertIsNone(renderer.renderer({"GSK_RENDERER": "cairo"}))

    def test_apply_on_every_computer(self) -> None:
        """A real graphics card and plenty of memory: cairo all the same; the computer is not even looked at."""

        environ: dict[str, str] = {}
        with mock.patch.object(renderer, "gpu_drivers", side_effect=AssertionError("looked at the cards")), \
                mock.patch.object(renderer, "memory_kib", side_effect=AssertionError("looked at the memory")):
            self.assertEqual("cairo", renderer.apply(environ))
            self.assertEqual({"GSK_RENDERER": "cairo"}, environ)
            environ = {"GSK_RENDERER": "vulkan"}
            self.assertIsNone(renderer.apply(environ))
            self.assertEqual({"GSK_RENDERER": "vulkan"}, environ)

    def test_opengl_costly(self) -> None:
        self.assertTrue(renderer.opengl_costly(set(), 8 * GIB))              # no graphics driver (a VM, simpledrm)
        self.assertTrue(renderer.opengl_costly({"virtio_gpu"}, 8 * GIB))
        self.assertTrue(renderer.opengl_costly({"i915"}, 2 * GIB))           # 2 GB lab computer
        self.assertFalse(renderer.opengl_costly({"i915"}, 8 * GIB))
        self.assertFalse(renderer.opengl_costly({"nouveau"}, None))

    def test_before_gtk(self) -> None:
        source = (ROOT / "usr/lib/python3/dist-packages/caramos_app_center/ui/app.py").read_text(encoding="utf-8")
        main = source[source.index("def main("):]
        self.assertLess(main.index("renderer.apply()"), main.index('gi.require_version("Gtk", "4.0")'))

    @unittest.skipUnless(CARAMOS_OTA_COPY.is_file(), "caramos-ota is not next to this package")
    def test_same_rule_as_caramos_ota(self) -> None:
        self.assertEqual(code(CARAMOS_OTA_COPY), code(ROOT / "usr/lib/python3/dist-packages/caramos_app_center/renderer.py"))


if __name__ == "__main__":
    unittest.main()
