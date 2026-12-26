"""The App Center's own record of what happened to an app (owner 2026-12-12, "Report this app"), so a report can carry
it without the person looking for logs:

- the log of each install, update and removal the App Center ran, per app: the last KEEP_RUNS runs, each cut to its last
  RUN_BYTES, in one small JSON file per app (record, runs, latest). The lines are the ones the window already gets from
  the helper (what apt, dpkg, flatpak or a recipe printed as root) or from the person's own jobs;
- what an app printed when the App Center opened it (launch_output): its standard output and errors go to a file per
  launcher, started again at each launch, so a report that it "does not open" carries its last lines (launch_tail).
  Apps opened from the Start menu are not followed: nothing else is read (no journal).

Everything stays in the cache folder (~/.cache/caramos-app-center/app-logs, 0700, files 0600) and leaves the computer
only inside a report, scrubbed (app_reports.scrub) and shown first. Without GTK.
"""

from __future__ import annotations

import contextlib
import json
import os
import re
import signal
import tempfile
import time
from collections.abc import Iterable, Iterator
from dataclasses import asdict, dataclass, field
from pathlib import Path

KEEP_RUNS = 3
RUN_BYTES = 64 * 1024        # the end of one run's log, or of what an app printed, that is kept or read
LAUNCH_LIMIT = 4 * 1024 * 1024   # an app that prints a lot: its launch file is cut back to nothing past this
KEPT_DAYS = 60
_NAME = re.compile(r"[^A-Za-z0-9._+-]+")


@dataclass(frozen=True)
class Run:
    action: str          # install, update, remove (reinstall counts as install)
    ok: bool
    when: float          # seconds since 1970
    lines: list[str] = field(default_factory=list)


def folder(environ=os.environ) -> Path:
    cache = environ.get("XDG_CACHE_HOME") or str(Path.home() / ".cache")
    return Path(cache) / "caramos-app-center" / "app-logs"


def _file_name(key: str, suffix: str) -> str:
    """A file name of the folder for an app id or a launcher: never a path elsewhere."""

    name = _NAME.sub("_", key).strip("._")[:120]
    return f"{name}{suffix}" if name else ""


def _ready(where: Path) -> Path:
    where.mkdir(parents=True, exist_ok=True, mode=0o700)
    os.chmod(where, 0o700)
    return where


def _tail(lines: Iterable[str], limit: int = RUN_BYTES) -> list[str]:
    kept: list[str] = []
    size = 0
    for line in reversed([str(line).rstrip("\n") for line in lines]):
        size += len(line.encode("utf-8", "replace")) + 1
        if size > limit:
            break
        kept.append(line)
    return kept[::-1]


def runs(key: str, where: Path | None = None) -> list[Run]:
    name = _file_name(key, ".json")
    if not name:
        return []
    try:
        data = json.loads(((where or folder()) / name).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    found = []
    for raw in data.get("runs", []) if isinstance(data, dict) else []:
        try:
            found.append(Run(str(raw["action"]), bool(raw["ok"]), float(raw["when"]),
                             [str(line) for line in raw["lines"]]))
        except (KeyError, TypeError, ValueError):
            continue
    return found


def record(keys: Iterable[str], action: str, lines: Iterable[str], *, ok: bool, when: float | None = None,
           where: Path | None = None) -> None:
    """Keep this run's log for the app (under each of its names: its catalog id, Flathub id, packages)."""

    where = where or folder()
    run = Run(action, ok, time.time() if when is None else when, _tail(lines))
    try:
        _ready(where)
        for key in dict.fromkeys(k for k in keys if k):
            name = _file_name(key, ".json")
            if not name:
                continue
            kept = sorted([run] + runs(key, where), key=lambda r: -r.when)[:KEEP_RUNS]
            handle, temp = tempfile.mkstemp(dir=where, prefix=".run-")
            try:
                with os.fdopen(handle, "w", encoding="utf-8") as out:
                    json.dump({"runs": [asdict(r) for r in kept]}, out, ensure_ascii=False)
                os.replace(temp, where / name)
            except BaseException:
                Path(temp).unlink(missing_ok=True)
                raise
        _forget_old(where)
    except OSError:
        pass   # a full disk or a read-only cache: the report then has no log, the job itself went on


def latest(keys: Iterable[str], where: Path | None = None) -> Run | None:
    """The newest run of any of the app's names."""

    found = [run for key in dict.fromkeys(keys) for run in runs(key, where)[:1]]
    return max(found, key=lambda r: r.when, default=None)


def _forget_old(where: Path, now: float | None = None) -> None:
    limit = (time.time() if now is None else now) - KEPT_DAYS * 86400
    for path in where.iterdir():
        try:
            if path.stat().st_mtime < limit:
                path.unlink()
        except OSError:
            continue


# --- What an app printed when the App Center opened it ----------------------------------------------------------------

def launch_file(desktop_id: str, where: Path | None = None) -> Path:
    return (where or folder()) / (_file_name(desktop_id, ".out") or "app.out")


@contextlib.contextmanager
def launch_output(desktop_id: str, where: Path | None = None) -> Iterator[int]:
    """A descriptor for the app's standard output and errors, started again at each launch. Opened for appending, so
    trim_launch_files can cut it while the app writes. Closed here once the app has its own copy."""

    where = where or folder()
    _ready(where)
    trim_launch_files(where=where)
    fd = os.open(launch_file(desktop_id, where), os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_APPEND | os.O_CLOEXEC,
                 0o600)
    try:
        yield fd
    finally:
        os.close(fd)


def launch_tail(desktop_ids: Iterable[str], where: Path | None = None) -> list[str]:
    """The last lines the app printed, from the launcher the App Center opened last."""

    files = []
    for desktop_id in dict.fromkeys(desktop_ids):
        path = launch_file(desktop_id, where)
        try:
            files.append((path.stat().st_mtime, path))
        except OSError:
            continue
    if not files:
        return []
    path = max(files)[1]
    try:
        with path.open("rb") as handle:
            handle.seek(max(0, path.stat().st_size - RUN_BYTES))
            data = handle.read(RUN_BYTES)
    except OSError:
        return []
    lines = data.decode("utf-8", "replace").splitlines()
    if len(data) == RUN_BYTES and lines:
        lines = lines[1:]   # the first line was cut
    return _tail(line for line in lines if line.strip())


# An app the App Center opened that stops with an error within this many seconds did not open (owner check 13/12:
# WordGrinder's window build closed at once, and nothing said so).
QUICK_EXIT_SECONDS = 10
# Signals that a person or the session sends to close an app: not a failure of the app.
_CLOSING_SIGNALS = (signal.SIGTERM, signal.SIGINT, signal.SIGHUP)


# Chrome, and the browsers made of it: the person closed the window with the terms of the first start (Chromium's
# "EULA refused"). Seen with Chrome and Cốc Cốc on 27/12/2026: closing Google's terms was reported as a crash.
TERMS_CLOSED = 28
_CHROMIUM = ("google-chrome", "com.google.Chrome", "coccoc-browser", "microsoft-edge", "com.microsoft.Edge")


def quick_failure(wait_status: int, seconds: float, desktop_id: str = "") -> str:
    """How the app stopped (for the team, in English), when it stopped with an error within QUICK_EXIT_SECONDS of
    its launch; "" when it ran longer, ended well (a launcher that hands over to a running copy exits 0), or was
    closed (SIGTERM, SIGINT, SIGHUP)."""

    if seconds > QUICK_EXIT_SECONDS:
        return ""
    code = os.waitstatus_to_exitcode(wait_status)
    if code == TERMS_CLOSED and desktop_id.startswith(_CHROMIUM):
        return ""
    if code > 0:
        return f"exited with code {code}"
    if code < 0 and -code not in _CLOSING_SIGNALS:
        return f"stopped by signal {-code}"
    return ""


def trim_launch_files(limit: int = LAUNCH_LIMIT, where: Path | None = None) -> None:
    """An app that prints without end (and runs for days) does not fill the disk: past limit, its file is emptied."""

    where = where or folder()
    try:
        paths = list(where.glob("*.out"))
    except OSError:
        return
    for path in paths:
        try:
            if path.stat().st_size > limit:
                os.truncate(path, 0)
        except OSError:
            continue
