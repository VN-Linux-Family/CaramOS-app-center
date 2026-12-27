"""After a failed install or removal: ask VNLF for help with what the helper logged, and the words of the dialog that
says why a job failed (the helper's codes in plain words).

The install view keeps each app's helper output while it runs. "Ask for help" saves the output of the apps
that failed to ~/.cache/caramos-app-center/install-failure.log and opens Feedback & Help (caramos-help, part
of caramos-ota) with that file, which takes personal data out of it and attaches it for VNLF's team only.
"""

from __future__ import annotations

import functools
import os
import subprocess
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from .catalog import App
from .i18n import _
from . import system_updates

HELP_COMMAND = "/usr/bin/caramos-help"
MAX_LINES = 400   # the end of each app's output
# The end of a failed job's output that its dialog shows under Details when the helper named no failed item.
FAILURE_LOG_LINES = 10


@functools.cache
def help_available() -> bool:
    """caramos-help is there and takes --log: caramos-ota older than the App Center's button has no such option."""

    if not os.access(HELP_COMMAND, os.X_OK):
        return False
    try:
        result = subprocess.run([HELP_COMMAND, "--help"], check=False, capture_output=True, text=True, timeout=10)
    except (OSError, subprocess.SubprocessError):
        return False
    return "--log" in result.stdout


def failure_log_path() -> Path:
    cache = os.environ.get("XDG_CACHE_HOME") or os.path.join(os.path.expanduser("~"), ".cache")
    return Path(cache) / "caramos-app-center" / "install-failure.log"


def _version() -> str:
    try:
        result = subprocess.run(["dpkg-query", "-W", "-f=${Version}", "caramos-app-center"], check=False,
                                capture_output=True, text=True, timeout=10)
    except (OSError, subprocess.SubprocessError):
        return "?"
    return result.stdout.strip() or "?"


def failed(apps: Sequence[App], results: Mapping[str, tuple[bool, str]]) -> list[App]:
    return [app for app in apps if not results.get(app.id, (False, ""))[0]]


def failure_log_text(action: str, apps: Sequence[App], results: Mapping[str, tuple[bool, str]],
                     logs: Mapping[str, Sequence[str]], version: str | None = None,
                     when: datetime | None = None) -> str:
    moment = (when or datetime.now()).astimezone().isoformat(timespec="seconds")
    lines = [f"App Center {version or _version()}: {action} failed at {moment}"]
    for app in failed(apps, results):
        error = results.get(app.id, (False, ""))[1]
        lines += ["", f"== {app.name} ({app.id}, {app.method}: {', '.join(app.targets)}) ==",
                  f"Reason: {error or 'not started'}"]
        output = list(logs.get(app.id, ()))[-MAX_LINES:]
        lines += output or ["(no output)"]
    return "\n".join(lines) + "\n"


def ask_for_help(action: str, apps: Sequence[App], results: Mapping[str, tuple[bool, str]],
                 logs: Mapping[str, Sequence[str]], message: str, when: datetime | None = None) -> bool:
    """Save the failed apps' output and open Feedback & Help with it and message; False when that did not work.
    when: the time the apps failed."""

    if not failed(apps, results):
        return False
    path = failure_log_path()
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(failure_log_text(action, apps, results, logs, when=when), encoding="utf-8")
        subprocess.Popen([HELP_COMMAND, "--type", "bug", "--message", message, "--log", str(path)],
                         stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                         start_new_session=True)
    except OSError:
        return False
    return True


def failure_text(event: dict) -> str:
    """Why an app was not installed: in the user's language when the helper knows, else what it reported."""

    return explained_text(event) or str(event.get("error") or "")


def _code_sentences() -> dict[str, str]:
    """The codes of the helper's verbs besides install and remove (helper_actions.ERRORS, unknown-unit, refresh-errors),
    as the person reads them. With CaramOS' background system updates (system_updates.py) Linux Mint's Update Manager
    is hidden, so the sentences do not send anyone there."""

    sentences = _code_sentences_mint()
    if system_updates.state().available:
        sentences.update({
            "would-remove": _("Updating it would remove other software, so the App Center left it as it is."),
            "no-upgrade": _("The App Center does not update it: CaramOS installs it with the system updates, or Driver "
                            "Check or the Update Center does."),
        })
    return sentences


def _code_sentences_mint() -> dict[str, str]:
    return {
        "locked": _("The computer needs it as it is, so the App Center changed nothing."),
        "changed": _("The computer changed while the App Center was checking, so nothing was done. Try again."),
        "simulation-failed": _("The App Center could not tell what this would change, so it did nothing. "
                               "Try again later."),
        "would-remove": _("Updating it would remove other software, so the App Center left it as it is. Update it "
                          "through the Update Manager."),
        "not-installed": _("It is not on this computer any more."),
        "no-upgrade": _("The App Center does not update it: the Update Manager, Driver Check or the Update Center "
                        "does."),
        "not-available": _("The software sources of this computer do not have it."),
        "reinstall-unavailable": _("The installed version can no longer be downloaded, so it cannot be reinstalled."),
        "unknown-unit": _("This service is not on this computer any more."),
        "refresh-errors": _("Some software sources could not be reached. Check the Internet connection, then try "
                            "again."),
        "network": _("The download stopped because the Internet connection was lost. Check the connection, then try "
                     "again."),
        "disk-full": _("The disk is full. Free some space, for example on the Cleanup page, then try again."),
        # Installer files a person opened (local_install.py)
        "file-unreadable": _("The file could not be read. It may have been moved or deleted: open it again."),
        "architecture": _("This file is made for another kind of computer, so it cannot be installed."),
        "unmet": _("The software sources do not have everything this app needs, so nothing was installed."),
        "not-ours": _("Something with the same name is already installed and was not installed by the App Center, "
                      "so nothing was changed."),
    }


def explained_text(event: dict) -> str:
    """failure_text in the user's language, when the event has a code the App Center explains; else "" (the helper's
    own words, in English, then belong under Details only)."""

    code = event.get("code")
    packages = ", ".join(str(name) for name in event.get("packages") or [])
    if code == "broken-packages" and packages:
        text = _("%s did not finish installing, so every other install fails too.") % packages
        if "nvidia" in packages:
            text += " " + _("Open Driver Check to replace the NVIDIA driver, then try again.")
        return text
    if code == "needed-by":
        # A part of the system (a Linux Mint metapackage) is not for the user to remove: no advice to remove it.
        system = ", ".join(str(name) for name in event.get("system") or [])
        if system:
            return _("Another part of the system needs it (%s), so the App Center does not remove it.") % system
        if packages:
            return _("Other software on this computer needs it: %s. Remove that software first.") % packages
    if code == "busy":
        if system_updates.state().available:
            return _("Another program is installing software (CaramOS' system updates or the CaramOS installer). "
                     "Wait until it is done, then try again.")
        return _("Another program is installing software (the CaramOS installer or the Update Manager). "
                 "Wait until it is done, then try again.")
    return _code_sentences().get(str(code or ""), "")


@dataclass(frozen=True)
class FailureText:
    heading: str
    body: str
    details: str  # the helper's own words, under Details; "" when it gave none


def _failure_headings() -> dict[str, str]:
    return {"update": _("%s was not updated"), "update-all": _("Some updates were not installed"),
            "reinstall": _("%s was not reinstalled"),
            "remove": _("%s was not removed"), "start": _("%s did not start"), "stop": _("%s did not stop"),
            "restart": _("%s did not restart"), "enable": _("%s does not start with the computer yet"),
            "disable": _("%s still starts with the computer"), "logs": _("The logs of %s could not be read")}


# The actions that need the Internet: a failure of one while the computer is offline says so (failure_dialog_text).
NETWORK_ACTIONS = ("reinstall", "update", "update-all")


def failure_dialog_text(action: str, name: str, result, helped: bool, *, offline: bool = False) -> FailureText:
    """The dialog after an entry's job failed (ui/entry_actions.py): the heading of the action, the helper's codes in
    plain words, once each (explained_text), and its own words only under Details: each failed item with its error,
    or its code when it gave none, else the end of the job's output. Without a code the App Center explains, the body
    says how to get help: the Ask for help button when Feedback & Help takes the log (helped, help_available), else
    Feedback & Help with the details. offline: the window's network test said offline for a job that needs the Internet
    (NETWORK_ACTIONS): its sentence replaces the generic one. result: a ui.jobs.JobResult (its events, failed and logs); name: the entry's."""

    events = [result.events[item] for item in result.failed if item in result.events]
    sentences: list[str] = []
    for event in events:
        sentence = explained_text(event)
        if sentence and sentence not in sentences:
            sentences.append(sentence)
    if not sentences and offline and action in NETWORK_ACTIONS:
        sentences.append(_("The computer has no Internet connection, so the App Center could not do this. Connect to "
                           "the Internet, then try again."))
    if not sentences:
        sentences.append(_("The App Center could not finish. Try again later. If it still fails, press Ask for help "
                           "to send VNLF what happened.") if helped else
                         _("The App Center could not finish. Try again later. If it still fails, send the details "
                           "below from Feedback & Help."))
    details = "\n".join(f"{event.get('id', '')}: {event.get('error') or event.get('code') or ''}" for event in events)
    heading = _failure_headings()[action]
    return FailureText(heading % name if "%s" in heading else heading, " ".join(sentences),
                       details or "\n".join(result.logs[-FAILURE_LOG_LINES:]))
