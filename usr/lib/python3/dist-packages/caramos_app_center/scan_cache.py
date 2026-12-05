"""What the scan child keeps between scans: who owns which file (dpkg) and what apt says about each package.

Both answers only change when dpkg's or apt's inputs change, so each file stores its answers with a key made from the
stat of those inputs. A key that differs from the stored one means the answers are not used. The files are only a
speed-up for display: a missing, broken or foreign file is the same as no cache, and saving never fails the scan."""

from __future__ import annotations

import json
import os
import tempfile
from collections.abc import Mapping
from pathlib import Path

VERSION = 1
MAX_BYTES = 2_000_000  # a larger file is not ours (a real one is well under 1 MB)


def _stat(path: Path, *fields: str):
    try:
        info = path.stat()
    except OSError:
        return None
    return [getattr(info, field) for field in fields]


def _mtime(path: Path):
    found = _stat(path, "st_mtime_ns")
    return found[0] if found else None


def _entries(folder: Path):
    """Sorted [name, mtime_ns, size] of what is in a folder, None when it cannot be listed."""

    try:
        with os.scandir(folder) as scan:
            found = []
            for entry in scan:
                try:
                    info = entry.stat()
                    found.append([entry.name, info.st_mtime_ns, info.st_size])
                except OSError:
                    found.append([entry.name, None, None])
    except OSError:
        return None
    return sorted(found)


def dpkg_key(root: Path) -> list:
    """The inputs of dpkg-query -S: the status file (a new file replaces it on every change), the info and updates
    folders, the diversions."""

    dpkg = root / "var/lib/dpkg"
    return [_stat(dpkg / "status", "st_mtime_ns", "st_size", "st_ino"), _mtime(dpkg / "info"),
            _mtime(dpkg / "updates"), _stat(dpkg / "diversions", "st_mtime_ns", "st_size")]


APT_ENVIRONMENT = ("LANGUAGE", "LC_ALL", "LC_MESSAGES", "LANG", "APT_CONFIG")


def apt_key(root: Path, environ: Mapping[str, str]) -> list:
    """The inputs of apt's view of the packages: dpkg's, the architectures, the lists folder (apt renames new lists into
    it), the apt configuration, and the environment that picks the language of the summaries and apt's configuration."""

    apt = root / "etc/apt"
    both = ("st_mtime_ns", "st_size")
    return [*dpkg_key(root), _stat(root / "var/lib/dpkg/arch", *both), _mtime(root / "var/lib/apt/lists"),
            _stat(apt / "sources.list", *both), _stat(apt / "preferences", *both), _entries(apt / "sources.list.d"),
            _entries(apt / "preferences.d"), _entries(apt / "apt.conf.d"), _stat(apt / "apt.conf", *both),
            [environ.get(name, "") for name in APT_ENVIRONMENT]]


def load(path: Path, key: list) -> dict:
    """The stored answers when the file was saved for exactly `key`, else {}. Never raises."""

    try:
        if path.stat().st_size > MAX_BYTES:
            return {}
        stored = json.loads(path.read_text(encoding="utf-8"))
        if (isinstance(stored, dict) and stored.get("version") == VERSION and isinstance(stored.get("data"), dict)
                and stored.get("key") == json.loads(json.dumps(key))):
            return stored["data"]
    except Exception:  # unreadable, not JSON, odd content: no cache
        pass
    return {}


def save(path: Path, key: list, data: dict) -> None:
    """Write the file atomically (a temporary file next to it, then a rename). Errors are ignored."""

    temporary = None
    try:
        text = json.dumps({"version": VERSION, "key": key, "data": data}, ensure_ascii=False, separators=(",", ":"))
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        descriptor, temporary = tempfile.mkstemp(dir=path.parent, prefix=path.name + ".")
        try:
            handle = os.fdopen(descriptor, "w", encoding="utf-8")
        except BaseException:
            os.close(descriptor)
            raise
        with handle:
            handle.write(text)
        os.replace(temporary, path)
        temporary = None
    except (OSError, TypeError, ValueError):
        pass
    finally:
        if temporary is not None:
            try:
                os.unlink(temporary)
            except OSError:
                pass
