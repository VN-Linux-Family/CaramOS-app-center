"""The Cleanup page's data (ui/cleanup.py): what can go to give disk space back, measured without root, and the account's
own cleaning. No GTK here.

- The Trash, emptied with `gio trash --empty` (every trash folder of the account, other disks too).
- Thumbnails (~/.cache/thumbnails): made again when a folder is opened.
- Data of Flatpak apps that are no longer installed (~/.var/app/<id>): moved to the Trash, so it can come back.
- Packages nothing needs any more (apt-get autoremove's list: old kernels, libraries of removed apps): removed by the
  helper's pkg-remove, which checks them again as root.
- Downloaded package files (/var/cache/apt/archives): removed by the helper's apt-clean.
- Flatpak runtimes nothing uses any more (flatpak_ops.unused_runtimes): removed by the helper's flatpak-unused, which
  checks them again as root.
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from pathlib import Path

from . import flatpak_ops
from .detect import Runner, parse_flatpak_list
from .protected import APT_SIM

TRASH = Path(".local/share/Trash")
THUMBNAILS = Path(".cache/thumbnails")
APP_DATA = Path(".var/app")
APT_ARCHIVES = Path("/var/cache/apt/archives")
_REMV = re.compile(r"^Remv (\S+)")


@dataclass(frozen=True)
class Leftover:
    app_id: str
    path: str
    size: int


@dataclass(frozen=True)
class Cleanup:
    trash_items: int = 0
    trash_bytes: int = 0
    thumbnails_bytes: int = 0
    apt_cache_bytes: int = 0
    autoremove: list[tuple[str, int]] = field(default_factory=list)   # (package, installed bytes)
    leftovers: list[Leftover] = field(default_factory=list)
    runtimes: list[tuple[str, int]] = field(default_factory=list)   # (Flatpak runtime ref, installed bytes)

    @property
    def autoremove_bytes(self) -> int:
        return sum(size for _name, size in self.autoremove)

    @property
    def runtimes_bytes(self) -> int:
        return sum(size for _ref, size in self.runtimes)

    @property
    def total(self) -> int:
        return (self.trash_bytes + self.thumbnails_bytes + self.apt_cache_bytes + self.autoremove_bytes
                + sum(leftover.size for leftover in self.leftovers) + self.runtimes_bytes)


def folder_bytes(path: Path) -> int:
    """The bytes of the files under path, not following links; 0 for what cannot be read."""

    if path.is_symlink():
        return 0
    total = 0
    for top, _dirs, files in os.walk(path, onerror=lambda _error: None):
        for name in files:
            try:
                total += os.lstat(os.path.join(top, name)).st_size
            except OSError:
                continue
    return total


def trash_size(home: Path) -> tuple[int, int]:
    """(items, bytes) of the account's Trash on the home disk."""

    files = home / TRASH / "files"
    try:
        items = sum(1 for _ in files.iterdir())
    except OSError:
        return 0, 0
    return items, folder_bytes(files)


def apt_cache_bytes(archives: Path = APT_ARCHIVES) -> int:
    total = 0
    for folder in (archives, archives / "partial"):
        try:
            total += sum(path.stat().st_size for path in folder.glob("*.deb") if path.is_file())
        except OSError:
            continue
    return total


def parse_autoremove(output: str) -> list[str]:
    """The packages of an `apt-get -s autoremove`, in its order."""

    return [match.group(1) for line in output.splitlines() if (match := _REMV.match(line))]


def parse_sizes(output: str) -> dict[str, int]:
    """dpkg-query's `name<TAB>Installed-Size` (KiB) lines, as bytes."""

    sizes = {}
    for line in output.splitlines():
        name, _, kib = line.partition("\t")
        if name and kib.strip().isdigit():
            sizes[name] = int(kib) * 1024
            sizes.setdefault(name.split(":")[0], int(kib) * 1024)   # libfoo1:amd64, as apt names it: libfoo1
    return sizes


def autoremovable(run: Runner) -> list[tuple[str, int]]:
    names = parse_autoremove(run([*APT_SIM, "autoremove"]))
    if not names:
        return []
    sizes = parse_sizes(run(["dpkg-query", "-W", "-f", "${binary:Package}\t${Installed-Size}\n", "--", *names]))
    return [(name, sizes.get(name, 0)) for name in names]


def leftovers(home: Path, installed: set[str]) -> list[Leftover]:
    """The data folders of Flatpak apps this account no longer has, biggest first; empty ones are left alone."""

    found = []
    try:
        folders = [path for path in (home / APP_DATA).iterdir() if path.is_dir() and not path.is_symlink()]
    except OSError:
        return []
    for path in folders:
        if path.name not in installed and (size := folder_bytes(path)) > 0:
            found.append(Leftover(path.name, str(path), size))
    return sorted(found, key=lambda leftover: -leftover.size)


def measure(home: Path, run: Runner, archives: Path = APT_ARCHIVES,
            unused: Callable[[], list[tuple[str, int]]] = flatpak_ops.unused_runtimes) -> Cleanup:
    """Everything, in a worker thread: a few seconds on a full disk."""

    installed = parse_flatpak_list(run(["flatpak", "list", "--app", "--columns=application"]))
    items, trash = trash_size(home)
    return Cleanup(items, trash, folder_bytes(home / THUMBNAILS), apt_cache_bytes(archives), autoremovable(run),
                   leftovers(home, installed), unused())


def runtime_name(ref: str) -> str:
    """"runtime/org.freedesktop.Platform/x86_64/26.08" as "org.freedesktop.Platform 26.08"."""

    parts = ref.split("/")
    return f"{parts[1]} {parts[3]}" if len(parts) == 4 else ref


# The account's own cleaning (no password) ---------------------------------------------------------------------------

def empty_trash() -> None:
    subprocess.run(["gio", "trash", "--empty"], check=True, capture_output=True, timeout=600)


def clear_thumbnails(home: Path) -> None:
    shutil.rmtree(home / THUMBNAILS, ignore_errors=True)


# The last words of an app id that are not its name (org.telegram.desktop is Telegram's).
_NOT_NAMES = {"desktop", "app", "client", "linux", "flatpak"}


def leftover_name(app_id: str, names: Mapping[str, str]) -> str:
    """The name a row of an app's left data shows (owner check 13/12: Notion's said "notion"): the catalog's name of
    the app (names: Flatpak id to name), else the last word of its id that is a name, with a capital."""

    if app_id in names:
        return names[app_id]
    words = [word for word in app_id.split(".") if word]
    while len(words) > 1 and words[-1].lower() in _NOT_NAMES:
        words.pop()
    word = words[-1] if words else app_id
    return word[:1].upper() + word[1:] if word.islower() else word


def trash_leftover(leftover: Leftover, home: Path) -> None:
    """Into the Trash: only a folder right under ~/.var/app."""

    path = Path(leftover.path)
    if path.parent != home / APP_DATA or path.is_symlink():
        raise ValueError(f"not an app's data folder: {path}")
    subprocess.run(["gio", "trash", "--", str(path)], check=True, capture_output=True, timeout=600)
