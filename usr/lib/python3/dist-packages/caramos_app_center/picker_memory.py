"""What one account told the app picker: a suggested app the user unticked stays unticked (ticket H-1253).

The picker ticks every step's suggested apps (the catalog's "default") that are not installed, each time it opens, so
a user who did not want them had to untick them again at every open. A suggestion the user unticks, or an app they
remove in the App Center, is now kept in a small file of their account, ~/.config/caramos-app-center/picker.json
({"unticked": ["google-chrome", ...]}), and the picker does not tick it again; ticking it again forgets it.

A missing or unreadable file means nothing was unticked. A file that cannot be written only loses the memory: the
picker works as before.
"""

from __future__ import annotations

import json
import os
import sys
import tempfile
from collections.abc import Mapping
from pathlib import Path

FILE_NAME = "picker.json"


def memory_file(environ: Mapping[str, str] | None = None) -> Path:
    env = os.environ if environ is None else environ
    base = env.get("XDG_CONFIG_HOME") or str(Path(env.get("HOME", "~")).expanduser() / ".config")
    return Path(base) / "caramos-app-center" / FILE_NAME


def read_unticked(path: Path) -> set[str]:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return set()
    items = data.get("unticked") if isinstance(data, Mapping) else None
    if not isinstance(items, list):
        return set()
    return {item for item in items if isinstance(item, str) and item}


def write_unticked(path: Path, unticked: set[str]) -> None:
    """Replace the file in one step, so a crash or a full disk never leaves half of it."""

    path.parent.mkdir(parents=True, exist_ok=True)
    fd, staging = tempfile.mkstemp(prefix=f".{path.name}.", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump({"unticked": sorted(unticked)}, handle)
            handle.write("\n")
        os.replace(staging, path)
    except BaseException:
        try:
            os.unlink(staging)
        except OSError:
            pass
        raise


class PickerMemory:
    """The suggested apps one account unticked. Without a path (the tests) it lasts only as long as the object."""

    def __init__(self, path: Path | None = None) -> None:
        self.path = path
        self.unticked: set[str] = read_unticked(path) if path is not None else set()

    def untick(self, app_id: str) -> None:
        if app_id not in self.unticked:
            self.unticked.add(app_id)
            self._save()

    def tick(self, app_id: str) -> None:
        if app_id in self.unticked:
            self.unticked.discard(app_id)
            self._save()

    def _save(self) -> None:
        if self.path is None:
            return
        try:
            write_unticked(self.path, self.unticked)
        except OSError as error:
            print(f"caramos-app-center: could not keep the picker's choices in {self.path}: {error}", file=sys.stderr)
