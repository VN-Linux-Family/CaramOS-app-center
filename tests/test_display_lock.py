"""display_lock: a second test run on the same X server waits until the first ends; without $DISPLAY nothing locks."""

from __future__ import annotations

import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
HOLD = "import display_lock, sys; print('held', flush=True); sys.stdin.read()"


class DisplayLockTests(unittest.TestCase):
    def run_python(self, code: str, display: str | None, **kwargs) -> subprocess.Popen:
        env = {key: value for key, value in os.environ.items() if key != "DISPLAY"}
        if display is not None:
            env["DISPLAY"] = display
        env["PYTHONPATH"] = str(HERE)
        return subprocess.Popen([sys.executable, "-c", code], env=env, text=True, stdin=subprocess.PIPE,
                                stdout=subprocess.PIPE, stderr=subprocess.PIPE, **kwargs)

    def test_a_second_run_on_the_same_display_waits_for_the_first(self) -> None:
        display = f":lock-test-{os.getpid()}"
        first = self.run_python(HOLD, display)
        self.addCleanup(first.kill)
        self.assertEqual("held", first.stdout.readline().strip())
        second = self.run_python(HOLD, display)
        self.addCleanup(second.kill)
        self.assertIn("waiting for it to end", second.stderr.readline())
        other = self.run_python(HOLD, display + "-other")   # another X server: no wait
        self.addCleanup(other.kill)
        self.assertEqual("held", other.stdout.readline().strip())
        first.stdin.close()   # the first run ends
        first.wait(10)
        self.assertEqual("held", second.stdout.readline().strip())
        for process in (second, other):
            process.stdin.close()
            process.wait(10)
        for process in (first, second, other):
            for stream in (process.stdout, process.stderr):
                stream.close()
        Path(tempfile.gettempdir(), f"caramos-app-center-tests-display_lock-test-{os.getpid()}.lock").unlink(
            missing_ok=True)
        Path(tempfile.gettempdir(), f"caramos-app-center-tests-display_lock-test-{os.getpid()}-other.lock").unlink(
            missing_ok=True)

    def test_no_display_no_lock(self) -> None:
        result = subprocess.run([sys.executable, "-c", "import display_lock; print(display_lock._held)"],
                                env={**{k: v for k, v in os.environ.items() if k != "DISPLAY"},
                                     "PYTHONPATH": str(HERE)}, capture_output=True, text=True, check=True)
        self.assertEqual("None", result.stdout.strip())


if __name__ == "__main__":
    unittest.main()
