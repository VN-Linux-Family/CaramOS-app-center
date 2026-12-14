"""caramos_app_center.renderer: cairo where OpenGL would run on the CPU or memory is 8 GB or less (as caramos-ota's
caramos_ota/gtk_renderer.py does for its own programs); opengl_costly() keeps the 4 GiB rule for WebKit."""

from __future__ import annotations

import unittest
from pathlib import Path
from unittest import mock

import display_lock  # noqa: F401 - one test run at a time on this X server (display_lock.py)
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
        self.assertEqual("cairo", renderer.renderer({}, set(), 16 * GIB))                 # no graphics card driver
        self.assertEqual("cairo", renderer.renderer({}, {"virtio_gpu"}, 16 * GIB))
        self.assertEqual("cairo", renderer.renderer({}, {"i915"}, 2 * GIB))
        self.assertEqual("cairo", renderer.renderer({}, {"i915"}, 8 * GIB))               # exactly 8 GiB
        self.assertEqual("cairo", renderer.renderer({}, {"amdgpu"}, 8 * GIB - 400 * 1024))  # an "8 GB" machine's MemTotal
        self.assertEqual("cairo", renderer.renderer({}, {"i915"}, 8 * GIB + 512 * 1024))  # the line, 8.5 GiB
        self.assertIsNone(renderer.renderer({}, {"i915"}, 8 * GIB + 513 * 1024))
        self.assertIsNone(renderer.renderer({}, {"i915"}, 12 * GIB - 400 * 1024))        # a "12 GB" machine
        self.assertIsNone(renderer.renderer({}, {"nouveau"}, None))
        self.assertIsNone(renderer.renderer({"GSK_RENDERER": "ngl"}, set(), 2 * GIB))   # the user's choice stays

    def test_apply(self) -> None:
        environ: dict[str, str] = {}
        with mock.patch.object(renderer, "gpu_drivers", return_value={"i915"}), \
                mock.patch.object(renderer, "memory_kib", return_value=8 * GIB - 300 * 1024):
            self.assertEqual("cairo", renderer.apply(environ))
            self.assertEqual({"GSK_RENDERER": "cairo"}, environ)
            environ = {"GSK_RENDERER": "vulkan"}
            self.assertIsNone(renderer.apply(environ))
            self.assertEqual({"GSK_RENDERER": "vulkan"}, environ)
        environ = {}
        with mock.patch.object(renderer, "gpu_drivers", return_value={"i915"}), \
                mock.patch.object(renderer, "memory_kib", return_value=16 * GIB):
            self.assertIsNone(renderer.apply(environ))
        self.assertEqual({}, environ)

    def test_opengl_costly(self) -> None:
        """WebKit's rule in the web windows stays at 4 GiB."""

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
