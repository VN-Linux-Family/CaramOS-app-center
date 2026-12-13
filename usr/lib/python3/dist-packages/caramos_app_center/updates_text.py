"""What the Updates page says and which rows it shows, without GTK (spec 7.5): the sentences of the rows, of the history
and of the top of the page, and, after a job, which rows did not update and why. The page only draws the answers."""

from __future__ import annotations

from datetime import datetime

from . import history, rowmodel, texts, updates
from .system_updates import BackgroundUpdates
from .i18n import _, ngettext
from .model import Entry, UpdateInfo

# What a row says when the helper left its package out because updating it would remove other software.
NEEDS_UPDATE_MANAGER_CODE = "would-remove"
# Who a failed "Update all" is about when more than one row, or a row and the system part, did not update.
SOME = "some"


# bg: CaramOS' own background system updates (system_updates.state()); BackgroundUpdates() on a computer whose
# caramos-ota is older than 1.5.4.9, where Linux Mint's Update Manager still updates the system and the kernel.

def intro_sentence(bg: BackgroundUpdates = BackgroundUpdates()) -> str:
    if bg.on:
        return _("CaramOS installs system updates by itself every day, the Linux kernel included. Here you update "
                 "right away, without waiting.")
    if bg.available:
        return _("Automatic system updates are off in the Update Center, so the system updates only when you update "
                 "it here.")
    return _("The computer still updates itself in the background, as before. Here you update right away, without "
             "waiting.")


def running_sentence() -> str:
    return _("CaramOS is installing system updates right now. What you update here waits until it is done.")


def stale_sentence() -> str:
    return _("The software list is more than a day old. Refreshing it needs the administrator password.")


def kernel_sentence(bg: BackgroundUpdates = BackgroundUpdates()) -> str:
    if bg.on:
        return _("CaramOS installs the Linux kernel by itself with the system updates. Graphics drivers update "
                 "through Driver Check.")
    if bg.available:
        return _("The Linux kernel installs with the automatic system updates: turn them on in the Update Center. "
                 "Graphics drivers update through Driver Check.")
    return _("The Linux kernel and graphics drivers update through the Update Manager.")


def checked_sentence(checked_at: str, now: datetime) -> str:
    """"Last checked at 9:12 today."; nothing when the scan's time cannot be read."""

    try:
        moment = datetime.fromisoformat(checked_at)
    except ValueError:
        return ""
    if moment.tzinfo is not None:
        moment = moment.astimezone().replace(tzinfo=None)
    return _("Last checked at %s.") % texts.clock_text(moment, now)


def app_sentence(info: UpdateInfo) -> str:
    """"Version 26.11.20 is out; this computer has 26.10.11." A Flatpak whose remote gives no version number says only
    that a new one is out."""

    if info.new and info.current:
        same = history.display_version(info.new)
        if same and same == history.display_version(info.current):
            # 4.0.5-1build5mint2+mint22 after 4.0.5-1build5mint1+wilma: the same version, packaged again.
            return _("A fix for version %s is out.") % same
        return _("Version %(new)s is out; this computer has %(current)s.") % {"new": info.new, "current": info.current}
    if info.new:
        return _("Version %s is out.") % info.new
    return _("A new version is out.")


def blocked_sentence(bg: BackgroundUpdates = BackgroundUpdates()) -> str:
    if bg.available:
        return _("Updating it would remove other software, so it stays as it is.")
    return _("Needs updating through the Update Manager.")


def system_sentence(view: updates.UpdatesView) -> str:
    """"126 parts, about 310 MB to download." """

    count = len(view.system)
    return ngettext("%(count)s part, %(size)s to download.", "%(count)s parts, %(size)s to download.", count) % {
        "count": texts.count_text(count), "size": texts.size_text(view.system_download_bytes)}


def caramos_sentence() -> str:
    return _("A new version is out. It installs through the Update Center.")


def nothing_sentence(online_failed: bool = False) -> str:
    """The empty list's sentence; after an online check that failed, it does not claim that all is up to date."""

    if online_failed:
        return _("No new versions found.")
    return _("Everything on this computer is up to date.")


def online_failed_sentence() -> str:
    return _("Could not check online for new versions. Check the Internet connection, then press Check again.")


def history_sentence(group: history.DayGroup) -> str:
    """"Zalo 26.11.20, LibreOffice 24.8.3 and 42 system parts."; "" for a day with nothing."""

    parts = list(group.items)
    if group.system_count:
        parts.append(ngettext("%d system part", "%d system parts", group.system_count) % group.system_count)
    if not parts:
        return ""
    if len(parts) == 1:
        return f"{parts[0]}."
    return _("%(first)s and %(last)s.") % {"first": ", ".join(parts[:-1]), "last": parts[-1]}


def empty_history_sentence() -> str:
    return _("Nothing was updated in the last 30 days.")


def blocked_packages(result) -> set[str]:
    """The packages the helper left out because updating them would remove other software (ui.jobs.JobResult)."""

    return {item for item in result.failed if result.events.get(item, {}).get("code") == NEEDS_UPDATE_MANAGER_CODE}


def row_blocked(info: UpdateInfo, entry: Entry, apt_updates: dict[str, UpdateInfo], blocked: set[str]) -> bool:
    """Every package that Update would send for this row is one the helper left out, so the row has no Update button."""

    if info.source != "apt":
        return False
    sent = rowmodel.entry_upgrade_packages(entry, apt_updates)
    return bool(sent) and all(package in blocked for package in sent)


def failed_subject(view: updates.UpdatesView | None, result) -> tuple[str, str]:
    """(action, name) for the failure dialog (problem.failure_dialog_text): "update" and the app's name when one app's
    row is all that did not update, else "update-all" and no name. view: the page as it was when the job began."""

    if view is None:
        return "update-all", ""
    apt_updates = updates.upgrade_packages(view)
    names: list[str] = []
    others = False
    for item in result.failed:
        owner = next((entry for entry, info in view.apps if _row_has(entry, info, item, apt_updates)), None)
        if owner is not None:
            if owner.name not in names:
                names.append(owner.name)
        else:
            others = True
    if len(names) == 1 and not others:
        return "update", names[0]
    return "update-all", ""


def updated_in_job(view: updates.UpdatesView | None, steps, result) -> tuple[set[str], bool]:
    """(the ids of the app rows, whether the system part) that a finished update job updated: every item of the row (or
    of every system package) was in the job and none failed. Nothing when the job was cancelled. view: the page as it was
    when the job began; steps: the job's steps."""

    if view is None or result.cancelled or (not result.ok and not result.failed):
        return set(), False   # a job that failed and names nothing: no row can be said to have updated
    sent: set[str] = set()
    for verb, items in steps:
        sent.update(item.partition("=")[2] if verb == "batch" else item for item in items)
    failed = set(result.failed)
    apt_updates = updates.upgrade_packages(view)

    def items_of(entry: Entry, info: UpdateInfo) -> set[str]:
        if info.source == "zalo":
            return {rowmodel.ZALO_RECIPE}
        if info.source == "recipe":
            return {entry.catalog_id} if entry.catalog_id else set()
        if info.source == "flatpak":
            return {entry.flatpak_id}
        return set(rowmodel.entry_upgrade_packages(entry, apt_updates))

    ids = {entry.id for entry, info in view.apps
           if (items := items_of(entry, info)) and items <= sent and not items & failed}
    names = {name for name, _old, _new in view.system}
    return ids, bool(names) and names <= sent and not names & failed


def _row_has(entry: Entry, info: UpdateInfo, item: str, apt_updates: dict[str, UpdateInfo]) -> bool:
    if info.source == "zalo":
        return item == rowmodel.ZALO_RECIPE
    if info.source == "recipe":
        return bool(entry.catalog_id) and item == entry.catalog_id
    if info.source == "flatpak":
        return item == entry.flatpak_id
    return item in rowmodel.entry_upgrade_packages(entry, apt_updates)
