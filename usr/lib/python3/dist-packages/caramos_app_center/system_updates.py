"""CaramOS' own background system updates (caramos-ota 1.5.4.9 and later, CaramOS PRs #176/#177): once a day
caramos-ota-system-update.service installs the waiting Ubuntu, Linux Mint and PPA updates by itself (security first,
at most 150 packages a run), the Linux kernel among them: the kernel group goes whole, with linux-modules-nvidia-*.
Linux Mint's Update Manager is hidden there. No GTK here.

What the App Center does with it
    - It still never installs or upgrades a kernel or a graphics driver (protected.json no_upgrade_patterns): the kernel
      is caramos-ota's job, done as one group; the drivers are Driver Check's.
    - Its own apt runs wait while the background run installs (helper.Helper._wait_for_system_updates), so the two
      never install the same packages at once.
    - The Updates page says plainly that CaramOS installs system updates by itself.

A computer with an older caramos-ota has none of it (no unit file): there the Update Manager updates the kernel, as
the page said before.
"""

from __future__ import annotations

import subprocess
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path

SERVICE = "caramos-ota-system-update.service"
UNIT_DIRS = (Path("/usr/lib/systemd/system"), Path("/lib/systemd/system"))
SETTINGS_FILE = Path("/etc/caramos-ota/auto-update.conf")
SETTING = "SYSTEM_UPDATES"
# systemctl is-active of a run that installs: "active" while it runs (Type=exec), "deactivating" while a shutdown waits
# for its install to end. "activating" is its wait before a retry (apt was busy): it installs nothing then.
RUNNING_STATES = ("active", "deactivating")


@dataclass(frozen=True)
class BackgroundUpdates:
    available: bool = False   # this caramos-ota installs system updates by itself
    enabled: bool = False     # and its switch ("Tự cài bản vá hệ thống", Update Center) is on

    @property
    def on(self) -> bool:
        return self.available and self.enabled


def _setting(text: str) -> bool | None:
    """SYSTEM_UPDATES of auto-update.conf, read as caramos-ota reads it: the last line wins; an unknown word is no
    answer."""

    value = None
    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        name, raw = line.split("=", 1)
        if name.strip() != SETTING:
            continue
        word = raw.strip().strip("\"'").strip().lower()
        value = True if word in ("yes", "true", "on", "1") else False if word in ("no", "false", "off", "0") else None
    return value


def state(unit_dirs: Sequence[Path] | None = None, settings: Path | None = None) -> BackgroundUpdates:
    """None: UNIT_DIRS and SETTINGS_FILE as they are when it is called (the tests set them)."""

    available = any((folder / SERVICE).is_file() for folder in (UNIT_DIRS if unit_dirs is None else unit_dirs))
    if not available:
        return BackgroundUpdates()
    try:
        text = (settings or SETTINGS_FILE).read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        text = ""   # no file: on, as caramos-ota has it
    return BackgroundUpdates(available=True, enabled=_setting(text) is not False)


def running(run: Callable[..., subprocess.CompletedProcess] = subprocess.run) -> bool:
    """Whether the background run is installing now."""

    try:
        done = run(["systemctl", "is-active", SERVICE], capture_output=True, text=True, timeout=10, check=False)
    except (OSError, subprocess.SubprocessError):
        return False
    return (done.stdout or "").strip() in RUNNING_STATES
