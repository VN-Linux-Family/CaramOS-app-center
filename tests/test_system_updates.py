"""CaramOS' background system updates (caramos-ota 1.5.4.9, CaramOS #176/#177) as the App Center sees them
(system_updates.py): whether the computer has them, the switch, whether they are installing now; the helper waiting
for them; the Updates page's sentences."""

from __future__ import annotations

import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from caramos_app_center import helper, problem, system_updates, updates_text
from caramos_app_center.catalog import load_catalog

ROOT = Path(__file__).resolve().parents[1]
CATALOG = ROOT / "usr/share/caramos-app-center/catalog.json"


class StateTests(unittest.TestCase):
    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.units = self.root / "units"
        self.units.mkdir()
        self.conf = self.root / "auto-update.conf"

    def state(self) -> system_updates.BackgroundUpdates:
        return system_updates.state([self.units], self.conf)

    def test_an_older_caramos_ota_has_none(self) -> None:
        self.assertEqual(system_updates.BackgroundUpdates(), self.state())
        self.assertFalse(self.state().on)

    def test_on_unless_the_switch_says_no(self) -> None:
        (self.units / system_updates.SERVICE).write_text("[Service]\n")
        self.assertTrue(self.state().on)   # no file: on, as caramos-ota has it
        for text, on in (("AUTO_UPDATE=no\n", True), ("SYSTEM_UPDATES=no\n", False), ("SYSTEM_UPDATES=\"off\"\n", False),
                         ("SYSTEM_UPDATES=no\nSYSTEM_UPDATES=yes\n", True), ("# SYSTEM_UPDATES=no\n", True),
                         ("SYSTEM_UPDATES=maybe\n", True)):
            with self.subTest(text=text):
                self.conf.write_text(text)
                self.assertEqual((True, on), (self.state().available, self.state().enabled))

    def test_running_only_while_it_installs(self) -> None:
        def answer(word):
            return lambda args, **kwargs: subprocess.CompletedProcess(args, 0, word + "\n", "")

        self.assertTrue(system_updates.running(answer("active")))
        self.assertTrue(system_updates.running(answer("deactivating")))   # a shutdown waits for its install
        for word in ("inactive", "activating", "failed", ""):   # activating: waiting to try again, apt was busy
            self.assertFalse(system_updates.running(answer(word)), word)

        def missing(args, **kwargs):
            raise FileNotFoundError("systemctl")

        self.assertFalse(system_updates.running(missing))


class HelperWaitTests(unittest.TestCase):
    """The App Center never installs beside the background run: its apt runs and recipes wait for it."""

    def setUp(self) -> None:
        self.helper = helper.Helper(load_catalog(CATALOG, recipe_dir=None))
        self.logged: list[str] = []
        self.helper._log = lambda app, line: self.logged.append(line)
        self.job = helper.helper_actions.stand_in("packages")

    def test_waits_while_it_installs(self) -> None:
        answers = iter([True, True, False])
        self.helper.system_updates_running = lambda: next(answers)
        with patch.object(helper.time, "sleep") as sleep:
            self.helper._wait_for_system_updates(self.job)
        self.assertEqual(1, sleep.call_count)
        self.assertEqual([helper.SYSTEM_UPDATES_WAITING], self.logged)

    def test_nothing_to_wait_for(self) -> None:
        self.helper.system_updates_running = lambda: False
        self.helper._wait_for_system_updates(self.job)
        self.assertEqual([], self.logged)

    def test_busy_after_the_longest_wait(self) -> None:
        self.helper.system_updates_running = lambda: True
        self.helper.system_updates_wait = 0
        with patch.object(helper.time, "sleep"), self.assertRaises(helper.InstallError) as caught:
            self.helper._wait_for_system_updates(self.job)
        self.assertEqual("busy", caught.exception.code)

    def test_the_lists_wait_too(self) -> None:
        waited = []
        self.helper._wait_for_system_updates = lambda app: waited.append(app)
        self.helper.apt_updated = True
        self.helper._update_lists_once(self.job)
        self.assertEqual([self.job], waited)

    def test_the_ui_words_the_wait(self) -> None:
        from caramos_app_center.ui import jobs

        self.assertEqual("Waiting for CaramOS to finish installing system updates…",
                         jobs.waiting_message(helper.SYSTEM_UPDATES_WAITING))


class SentenceTests(unittest.TestCase):
    OLD = system_updates.BackgroundUpdates()
    ON = system_updates.BackgroundUpdates(available=True, enabled=True)
    OFF = system_updates.BackgroundUpdates(available=True, enabled=False)

    def test_no_update_manager_once_caramos_updates_the_system(self) -> None:
        for bg in (self.ON, self.OFF):
            for text in (updates_text.intro_sentence(bg), updates_text.kernel_sentence(bg),
                         updates_text.blocked_sentence(bg)):
                self.assertNotIn("Update Manager", text)
        self.assertIn("Update Manager", updates_text.kernel_sentence(self.OLD))
        self.assertIn("Update Manager", updates_text.blocked_sentence(self.OLD))

    def test_the_helpers_reasons(self) -> None:
        with patch.object(system_updates, "state", lambda: self.ON):
            for code in ("would-remove", "no-upgrade", "busy"):
                self.assertNotIn("Update Manager", problem.explained_text({"code": code}), code)
        with patch.object(system_updates, "state", lambda: self.OLD):
            self.assertIn("Update Manager", problem.explained_text({"code": "no-upgrade"}))


if __name__ == "__main__":
    unittest.main()
