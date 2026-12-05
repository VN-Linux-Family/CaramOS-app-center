"""Development stand-in for the privileged helper: emits the same events without installing anything.

Used only when CARAMOS_APP_CENTER_FAKE_HELPER=1, to work on the UI without root or network.
Apps listed in CARAMOS_APP_CENTER_FAKE_FAIL (comma separated) fail, to show the error state; so do packages and units.
It checks no argument: the window's requests are checked by the real helper (helper_actions.py).
"""

from __future__ import annotations

import os
import sys
import time

from .events import emit
from .helper_actions import BATCH_VERBS, PACKAGE_VERBS

FAKE_JOURNAL = ("2026-12-05T08:00:00+07:00 caramos systemd[1]: Started the service.",
                "2026-12-05T08:00:01+07:00 caramos systemd[1]: (a line of the fake journal)")


def _progress(item_id: str, step_delay: float) -> None:
    for percent in range(0, 101, 5):
        emit("progress", id=item_id, percent=percent, message="")
        time.sleep(step_delay)


def _done(item_id: str, fail: set[str], failed: list[str]) -> None:
    if item_id in fail:
        emit("done", id=item_id, ok=False, error="simulated failure")
        failed.append(item_id)
    else:
        emit("done", id=item_id, ok=True)


def _group(action: str, args: list[str], fail: set[str], step_delay: float) -> list[str]:
    """The events of one verb, without finished: the ids that failed."""

    failed: list[str] = []
    if action in PACKAGE_VERBS or action == "apt-refresh":
        # One apt-get run: the events have the id "packages", each package its done.
        emit("start", id="packages", index=1, total=1, action=action)
        _progress("packages", step_delay)
        for name in args or ["packages"]:
            _done(name, fail, failed)
    elif action in ("service", "service-log") and args:
        unit = args[-1]
        verb = "service-log" if action == "service-log" else f"service-{args[0]}"
        emit("start", id=unit, index=1, total=1, action=verb)
        for line in FAKE_JOURNAL if action == "service-log" else ():
            emit("log", id=unit, line=line)
        _done(unit, fail, failed)
    else:
        # install, remove, flathub-*, recipe-reinstall: one app after the other.
        for index, app_id in enumerate(args, 1):
            emit("start", id=app_id, index=index, total=len(args), action=action)
            _progress(app_id, step_delay)
            _done(app_id, fail, failed)
    return failed


def main(argv: list[str]) -> int:
    action, args = (argv[0], argv[1:]) if argv else ("", [])
    fail = set(filter(None, os.environ.get("CARAMOS_APP_CENTER_FAKE_FAIL", "").split(",")))
    step_delay = float(os.environ.get("CARAMOS_APP_CENTER_FAKE_DELAY", "0.08"))
    failed = []
    if action == "batch":
        items = [arg.partition("=")[::2] for arg in args]
        for verb in BATCH_VERBS:  # the real helper's order
            values = [value for name, value in items if name == verb]
            if values:
                failed += _group(verb, values, fail, step_delay)
    else:
        failed = _group(action, args, fail, step_delay)
    emit("finished", ok=not failed, failed=failed)
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
