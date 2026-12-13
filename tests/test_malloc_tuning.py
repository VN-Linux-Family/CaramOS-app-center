"""caramos_app_center.malloc_tuning: freed memory goes back to the system (glibc's malloc)."""

from __future__ import annotations

import ctypes
import unittest
from pathlib import Path
from unittest import mock

from caramos_app_center import malloc_tuning

ROOT = Path(__file__).parents[1]


class FakeLibc:
    def __init__(self) -> None:
        self.calls: list[tuple] = []

    def mallopt(self, parameter, value) -> int:
        self.calls.append(("mallopt", parameter.value, value.value))
        return 1

    def malloc_trim(self, pad) -> int:
        self.calls.append(("malloc_trim", pad.value))
        return 1


class TuneTests(unittest.TestCase):
    def test_two_heaps_big_blocks_from_the_system_and_an_eager_trim(self) -> None:
        fake = FakeLibc()
        with mock.patch.object(malloc_tuning, "libc", return_value=fake):
            self.assertTrue(malloc_tuning.tune())
        self.assertEqual([("mallopt", -8, 2), ("mallopt", -3, 128 * 1024), ("mallopt", -1, 128 * 1024)], fake.calls)

    def test_nothing_without_glibc(self) -> None:
        with mock.patch.object(malloc_tuning, "libc", return_value=None):
            self.assertFalse(malloc_tuning.tune())
            malloc_tuning.release()

    def test_this_computers_glibc_takes_it(self) -> None:
        self.assertIsNotNone(malloc_tuning.libc())
        malloc_tuning.release()

    def test_before_gtk_and_its_threads(self) -> None:
        source = (ROOT / "usr/lib/python3/dist-packages/caramos_app_center/ui/app.py").read_text(encoding="utf-8")
        main = source[source.index("def main("):]
        self.assertLess(main.index("malloc_tuning.tune()"), main.index("import gi"))
        self.assertLess(main.index("malloc_tuning.tune()"), main.index("app_requests.start_login_check()"))


class ReleaserTests(unittest.TestCase):
    def test_a_burst_trims_once_after_the_last_call(self) -> None:
        timers: dict[int, object] = {}
        removed: list[int] = []

        def timeout_add(delay, callback):
            source = len(timers) + 1
            timers[source] = callback
            return source

        releaser = malloc_tuning.Releaser(timeout_add, removed.append, delay_ms=10)
        fake = FakeLibc()
        with mock.patch.object(malloc_tuning, "libc", return_value=fake):
            for _ in range(3):
                releaser.soon()
            self.assertEqual([1, 2], removed)
            self.assertFalse(timers[3]())
        self.assertEqual([("malloc_trim", 0)], fake.calls)


if __name__ == "__main__":
    unittest.main()
