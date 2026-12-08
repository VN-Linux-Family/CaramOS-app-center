"""The latest scan of the computer, for Installed, Updates and the sidebar's update count (spec 7.11).

The scan runs in a short child process (`nice -n 10 python3 -m caramos_app_center.inventory`, inventory.py) started
with Gio.Subprocess; the store keeps what it printed and tells its subscribers when a load starts and ends. A load
asked for while one runs makes one more run at the end, with everything asked for meanwhile. A scan still running
after SCAN_TIMEOUT seconds is stopped, so a scan that hangs cannot keep the store loading for good.

No `gi` at import (tests run without GTK), and the scan's own modules load with the first scan, not with the
window, so Suggestions opens as fast as before.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from ..history import DayGroup
    from ..inventory import Inventory
    from ..updates import UpdatesView

# A full scan takes seconds (5.1 s with --ram on the development machine); this leaves room for a slow disk and
# --updates network.
SCAN_TIMEOUT = 120


def scan_command(*, ram: bool, updates: str) -> list[str]:
    """inventory.inventory_command, imported when the first scan starts."""

    from .. import inventory

    return inventory.inventory_command(ram=ram, updates=updates)


class InventoryStore:
    def __init__(self, command: Callable[..., list[str]] = scan_command) -> None:
        self.command = command
        self.inventory: Inventory | None = None
        self.updates: UpdatesView | None = None
        self.history: list[DayGroup] = []
        self.loading = False
        # Why the last load failed ("" when it worked); the last result stays.
        self.error = ""
        self._subscribers: list[Callable[[], None]] = []
        self._again: tuple[bool, str] | None = None
        # The running scan's timer (0 when none), and whether the timer stopped it.
        self._timer = 0
        self._stopped = False
        # The updated rows dropped while the running scan works (drop_updates): it read the computer before.
        self._dropped: list[tuple[set[str], bool]] = []

    def subscribe(self, callback: Callable[[], None]) -> None:
        self._subscribers.append(callback)

    def load(self, *, ram: bool = False, updates: str = "local") -> None:
        """Scan the computer: ram measures each entry's memory; updates is "none", "local" (apt's lists and the
        last Flatpak check) or "network"."""

        if self.loading:
            if self._again is None:
                self._again = (ram, updates)
            else:
                from ..inventory import UPDATE_MODES   # from the least to the most it asks for

                asked_ram, asked_updates = self._again
                self._again = (asked_ram or ram, max(asked_updates, updates, key=UPDATE_MODES.index))
            return
        self.loading = True
        self._notify()
        self._spawn(ram, updates)

    def drop_updates(self, entry_ids: set[str], *, system: bool = False) -> None:
        """Updated rows leave the Updates page now (the sidebar count and the pages change at once); the scan that
        follows the job says what is really left. A scan already running when the update ended read the computer
        before it: its answer comes without these rows too, so the count does not go up again meanwhile."""

        if self.loading:
            self._dropped.append((set(entry_ids), system))
        if self.updates is None:
            return
        from ..updates import with_updates, without_updated

        self.updates = without_updated(self.updates, entry_ids, system=system)
        if self.inventory is not None:
            self.inventory = with_updates(self.inventory, self.updates)
        self._notify()

    def _spawn(self, ram: bool, updates: str) -> None:
        from gi.repository import Gio, GLib

        self._dropped = []   # this scan starts after every update ended so far
        try:
            process = Gio.Subprocess.new(self.command(ram=ram, updates=updates),
                                         Gio.SubprocessFlags.STDOUT_PIPE | Gio.SubprocessFlags.STDERR_PIPE)
        except GLib.Error as error:
            self._finish(error.message)
            return
        cancellable = Gio.Cancellable()
        self._stopped = False
        self._timer = GLib.timeout_add_seconds(SCAN_TIMEOUT, self._stop, process, cancellable)
        process.communicate_utf8_async(None, cancellable, self._on_output)

    def _stop(self, process, cancellable) -> bool:
        """The scan ran too long: end it. Cancelling the read also covers a program the scan started that still holds
        its output open; _on_output then reports it."""

        self._timer = 0
        self._stopped = True
        process.force_exit()
        cancellable.cancel()
        return False

    def _on_output(self, process, result) -> None:
        from gi.repository import GLib

        from ..inventory import parse_scan_output
        from ..updates import with_updates, without_updated

        if self._timer:
            GLib.source_remove(self._timer)
            self._timer = 0
        stopped = f"the scan was stopped after {SCAN_TIMEOUT} s"
        try:
            _ok, stdout, stderr = process.communicate_utf8_finish(result)
        except GLib.Error as error:
            self._finish(stopped if self._stopped else error.message)
            return
        if not process.get_successful():
            if self._stopped:
                self._finish(stopped)
                return
            lines = [line for line in (stderr or "").splitlines() if line.strip()]
            self._finish(lines[-1] if lines else "the scan did not finish")
            return
        try:
            inventory, view, history = parse_scan_output(stdout or "")
        except ValueError as error:
            self._finish(str(error))
            return
        if view is not None:
            for entry_ids, system in self._dropped:   # updated while this scan ran: its rows of them are old
                view = without_updated(view, entry_ids, system=system)
        # Each entry carries the update the Updates page offers for it: the Update buttons and the updates filter.
        self.inventory, self.updates, self.history = with_updates(inventory, view), view, history
        self._finish("")

    def _finish(self, error: str) -> None:
        self.error = error
        again, self._again = self._again, None
        if again is None:
            self.loading = False
            self._notify()
            return
        self._notify()   # what this run found; the next one follows
        self._spawn(*again)

    def _notify(self) -> None:
        for callback in list(self._subscribers):
            callback()
