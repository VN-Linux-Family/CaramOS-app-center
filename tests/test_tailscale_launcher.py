"""Tailscale in the menu (usr/lib/caramos-app-center/caramos-tailscale): Tailscale for Linux has no window, so a click
signs in, and asks for a password only when this account may not change Tailscale yet."""

from __future__ import annotations

import json
import os
import pwd
import subprocess
import tempfile
import time
import unittest
import xml.etree.ElementTree as ET
from pathlib import Path

ROOT = Path(__file__).parents[1]
PROGRAM = ROOT / "usr/lib/caramos-app-center/caramos-tailscale"
POLICY = ROOT / "usr/share/polkit-1/actions/net.vietnamlinuxfamily.caramos-app-center.policy"
SPEC = ROOT / "usr/share/caramos-app-center/recipes/specs/tailscale.json"
LINK = "https://login.tailscale.com/a/12ab34cd56ef"
INSTALLED = "/usr/lib/caramos-app-center/caramos-tailscale"
MACHINES = "https://login.tailscale.com/admin/machines"
USER = pwd.getpwuid(os.getuid()).pw_name

# Tailscale as far as the program sees it: a state, an operator, and the sign-in address `up` prints.
FAKE = '''#!/bin/sh
echo "tailscale $*" >> "{d}/log"
allowed() {{ [ "$(cat {d}/operator)" = "$USER" ] || {{ printf '%s\\n' "Access denied: checkprefs access denied" "" "Use 'sudo tailscale up'."; exit 1; }}; }}
case "$1" in
  status) [ -s "{d}/state" ] || exit 1; printf '{{"BackendState": "%s"}}\\n' "$(cat {d}/state)" ;;
  set) echo "${{2#--operator=}}" > "{d}/operator" ;;
  up) allowed; cat "{d}/up"; echo Running > "{d}/state"; exit "$(cat {d}/code)" ;;
  down) allowed; echo Stopped > "{d}/state" ;;
  ip) echo 100.101.102.103 ;;
esac
'''


class TailscaleLauncherTests(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)
        self.put(state="NeedsLogin", operator="", up=f"\nTo authenticate, visit:\n\n\t{LINK}\n\nSuccess.\n", code="0")
        self.program("tailscale", FAKE.format(d=self.dir))
        self.program("xdg-open", f'#!/bin/sh\necho "xdg-open $*" >> "{self.dir}/log"\n')
        self.program("notify-send", f'#!/bin/sh\nfor last; do :; done; echo "say $last" >> "{self.dir}/log"\n')
        # pkexec runs `caramos-tailscale operator` as root; here it does what that would.
        self.program("pkexec", f'#!/bin/sh\necho "pkexec $*" >> "{self.dir}/log"\n[ -e "{self.dir}/refuse" ] && exit 126\n'
                               f'exec "{self.dir}/bin/tailscale" set --operator={USER}\n')

    def put(self, **files: str) -> None:
        for name, content in files.items():
            (self.dir / name).write_text(content)

    def program(self, name: str, content: str) -> None:
        path = self.dir / "bin" / name
        path.parent.mkdir(exist_ok=True)
        path.write_text(content)
        path.chmod(0o755)

    def click(self, *args: str, lang: str = "en_US.UTF-8") -> tuple[int, list[str]]:
        env = {"PATH": f"{self.dir}/bin:/usr/bin:/bin", "HOME": str(self.dir), "LANG": lang}
        code = subprocess.run([str(PROGRAM), *args], env=env, timeout=30, stdout=subprocess.DEVNULL, check=False).returncode
        time.sleep(0.3)   # xdg-open runs beside it
        return code, (self.dir / "log").read_text().splitlines()

    def test_the_first_click_asks_once_for_a_password_and_opens_the_sign_in_page(self) -> None:
        code, log = self.click()
        self.assertEqual(0, code)
        self.assertEqual(1, log.count(f"pkexec {INSTALLED} operator"))
        self.assertEqual(1, log.count(f"xdg-open {LINK}"))
        self.assertEqual("say Connected. This computer's address: 100.101.102.103", log[-1])

    def test_later_clicks_need_no_password(self) -> None:
        self.put(state="Stopped", operator=USER, up="")
        code, log = self.click(lang="vi_VN.UTF-8")
        self.assertEqual(0, code)
        self.assertFalse([line for line in log if line.startswith(("pkexec", "xdg-open"))])
        self.assertEqual("say Đã kết nối. Địa chỉ của máy: 100.101.102.103", log[-1])

    def test_connected_it_opens_the_list_of_computers_and_changes_nothing(self) -> None:
        for state in ("Running", "NeedsMachineAuth"):
            with self.subTest(state=state):
                self.put(state=state, log="")
                self.assertEqual((0, ["tailscale status --json", f"xdg-open {MACHINES}"]), self.click())

    def test_disconnect(self) -> None:
        self.put(state="Running", operator=USER)
        code, log = self.click("down")
        self.assertEqual(0, code)
        self.assertEqual(["tailscale status --json", "tailscale down"], log[:2])
        self.assertTrue(log[-1].startswith("say Disconnected."))

    def test_a_password_window_that_was_closed_ends_it_quietly(self) -> None:
        self.put(refuse="")
        code, log = self.click()
        self.assertEqual(1, code)
        self.assertFalse([line for line in log if line.startswith(("say", "xdg-open"))])

    def test_the_password_question_has_words_of_its_own_and_only_for_that_step(self) -> None:
        # Without the action, polkit's question is in English and shows the command.
        actions = {action.get("id"): action for action in ET.parse(POLICY).getroot().iter("action")}
        action = actions["net.vietnamlinuxfamily.caramos-app-center.tailscale"]
        notes = {note.get("key"): note.text for note in action.iter("annotate")}
        self.assertEqual({"org.freedesktop.policykit.exec.path": INSTALLED, "org.freedesktop.policykit.exec.argv1": "operator"},
                         notes)
        self.assertEqual({"allow_any": "no", "allow_inactive": "no", "allow_active": "auth_admin"},
                         {rule.tag: rule.text for rule in action.find("defaults")})
        lang = "{http://www.w3.org/XML/1998/namespace}lang"
        self.assertEqual([None, "vi"], [message.get(lang) for message in action.iter("message")])

    def test_the_root_part_takes_no_account_from_the_caller(self) -> None:
        for env, args in (({}, ["operator"]), ({"PKEXEC_UID": "root"}, ["operator"]), ({"PKEXEC_UID": "0"}, ["operator"])):
            if env.get("PKEXEC_UID") == "0" and not os.geteuid():
                continue   # the tests as root in CI: this one would run the real program
            with self.subTest(env=env):
                done = subprocess.run([str(PROGRAM), *args], env={"PATH": "/usr/bin:/bin", **env}, stderr=subprocess.PIPE,
                                      text=True, check=False)
                self.assertEqual((1, "only for pkexec\n"), (done.returncode, done.stderr))

    def test_only_an_address_of_tailscale_is_opened(self) -> None:
        self.put(operator=USER, up="visit:\nhttps://login.tailscale.com.example/a/x\nfile:///etc/passwd\n")
        self.assertFalse([line for line in self.click()[1] if line.startswith("xdg-open")])

    def test_what_tailscale_says_when_it_fails_is_shown(self) -> None:
        self.put(operator=USER, up="first line\nno network here\n", code="1")
        code, log = self.click()
        self.assertEqual(1, code)
        self.assertEqual("say That did not work. Tailscale says: no network here", log[-1])

    def test_a_service_that_does_not_answer(self) -> None:
        self.put(state="")
        code, log = self.click()
        self.assertEqual(1, code)
        self.assertIn("service is not running", log[-1])

    def test_the_menu_entry_runs_it(self) -> None:
        entry = json.loads(SPEC.read_text(encoding="utf-8"))["files"][0]
        self.assertEqual("/usr/local/share/applications/tailscale.desktop", entry["path"])
        path = self.dir / "tailscale.desktop"
        path.write_text(entry["content"], encoding="utf-8")
        for run in ("Exec=/usr/lib/caramos-app-center/caramos-tailscale\n", "Exec=/usr/lib/caramos-app-center/caramos-tailscale down\n",
                    "TryExec=/usr/bin/tailscale\n"):
            self.assertIn(run, entry["content"])
        if Path("/usr/bin/desktop-file-validate").exists():
            done = subprocess.run(["desktop-file-validate", str(path)], stdout=subprocess.PIPE, text=True, check=False)
            self.assertEqual("", done.stdout)


if __name__ == "__main__":
    unittest.main()
