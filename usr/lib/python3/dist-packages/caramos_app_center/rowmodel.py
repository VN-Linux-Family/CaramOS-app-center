"""What the Installed page decides without GTK: which buttons a row gets, the section titles, filtering and sorting,
the sentences, the facts of the detail page, what a removal takes with it and the words of its dialog, the helper
steps of an entry's action and what a service's rows offer. The pages only draw the answers."""

from __future__ import annotations

import os
import re
from collections.abc import Callable, Collection, Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import date, datetime
from pathlib import Path

from . import history, pkgdb, protected, texts, typed_keys, updates
from .catalog import DEB_RE
from .detect import Runner
from .local_files import FILE_ID_RE
from .links import is_flathub_id
from .i18n import _, ngettext
from .model import Entry, Kind, Origin, Tab, UpdateInfo
from .pkgdb import Package
from .protected import RemovalPlan, load_protected, lock_context, plan_removal
from .units import Unit, visible_by_default

FILTERS = ("all", "user-installed", "preinstalled", "updates", "autostart", "running")
# The filters whose list holds the entries of both tabs.
BOTH_TABS = ("autostart", "running")
SORTS = ("name", "disk", "ram")
_PREINSTALLED = (Origin.PREINSTALLED, Origin.UPDATE_ADDED)
_NO_UPGRADE = (Kind.KERNEL, Kind.DRIVER)
# Running now lists what the person runs: the apps, the desktop, the CaramOS tools and the services they installed
# (Your apps). Round 2: it also listed the login screen ("Trình đăng nhập", lightdm with Xorg in its service), the
# session's helpers and every background service of the system, which nobody starts or closes there; System parts
# still shows them.
_NOT_ON_RUNNING_NOW = (Kind.SERVICE, Kind.SESSION, Kind.LIBRARY)
_RUNNING_UNIT_STATES = ("active", "reloading", "activating")
_TOOL_DESKTOP_IDS = {"update-center": "caramos-update-center.desktop", "driver-check": "caramos-driver-check.desktop"}
_LIST_CUT = 4
SERVICE_VERBS = ("start", "stop", "restart", "enable", "disable")
# What the root helper lets a person do to a unit (helper_actions.py, ruling R50), copied because the user's session
# never imports the helper's modules; a test keeps the copies the same. A unit file state outside SERVICE_FILE_STATES
# (static, masked, generated, transient…) belongs to the system, which starts the unit when something needs it.
SERVICE_FILE_STATES = frozenset({"enabled", "enabled-runtime", "disabled", "indirect"})
# A unit of protected.json's lock list is only started, and only when it is meant to run and has stopped.
LOCKED_START_FILE_STATES = frozenset({"enabled", "enabled-runtime", "indirect"})
# The file states whose "Start with the computer" switch does what it says (ruling R63): `systemctl disable` changes
# neither "indirect" (started through another unit) nor "enabled-runtime" (enabled until the next start), so their
# switch would turn itself back on after the next read.
SWITCH_FILE_STATES = frozenset({"enabled", "disabled"})
# The file states of a unit the system starts when something needs it, and of one switched off for good (ruling R63).
_STARTED_WHEN_NEEDED = frozenset({"static", "generated", "transient"})
_MASKED = frozenset({"masked", "masked-runtime"})
# The catalog's own removal (its recipe, its Flatpak, its website launcher); its apt and preinstalled apps are removed
# as the simulation's list of packages, which the catalog verb would refuse (preinstalled) or leave orphans of.
CATALOG_REMOVALS = ("recipe", "flatpak", "web")
# The recipe that puts the newest Zalo AppImage in place of the one the computer has (an update of Zalo).
ZALO_RECIPE = "zalo-full"


@dataclass(frozen=True)
class ButtonSpec:
    action: str  # "update", "reinstall", "remove", "open" or "open-tool"
    label: str
    style: str  # "tinted" or "suggested-action"
    sensitive: bool
    tooltip: str


@dataclass(frozen=True)
class DialogText:
    heading: str
    body: list[str]
    details: str
    allowed: bool


def tool_desktop_id(tool: str) -> str:
    return _TOOL_DESKTOP_IDS.get(tool, "")


def _tool_label(tool: str) -> str:
    return _("Open Driver Check") if tool == "driver-check" else _("Open the Update Center")


def is_web_app(entry: Entry) -> bool:
    """A website of the catalog in a window of its own: only its launcher (webapp.py), no package, Flatpak or file."""

    return bool(entry.catalog_id) and not (entry.packages or entry.flatpak_id or entry.appimage) \
        and f"caramos-web-{entry.catalog_id}.desktop" in entry.launchers


def _can_reinstall(entry: Entry) -> bool:
    """Round 2: a web app (TheColor.com) offered Reinstall, which has nothing to put back: its launcher is all of it."""

    return entry.kind not in _NO_UPGRADE and bool(entry.catalog_id or entry.flatpak_id or entry.packages) \
        and not is_web_app(entry)


def _inside(path: str, folder: str) -> bool:
    """path lies strictly inside folder, as written (no symlink is followed); an empty folder or / holds nothing."""

    folder = os.path.normpath(folder) if folder else ""
    return folder not in ("", "/", ".") and os.path.normpath(path).startswith(folder + "/")


def file_appimage_id(entry: Entry) -> str:
    """The file id of an AppImage the App Center installed from a file (/opt/caramos-apps/file-<name>/<name>.AppImage,
    local_install.Placement), which the helper's appimage-remove takes away; else ""."""

    parts = entry.appimage.split("/") if entry.appimage and not entry.catalog_id else []
    if len(parts) != 5 or parts[:3] != ["", "opt", "caramos-apps"]:
        return ""
    file_id = parts[3]
    return file_id if FILE_ID_RE.fullmatch(file_id) and parts[4] == f"{file_id[5:]}.AppImage" else ""


def _can_remove(entry: Entry, home: str) -> bool:
    """Nothing locks the entry and something removes it. An AppImage that no catalog app owns is removed by this
    account (useractions.remove_user_appimage), only inside the home folder, or by the helper (appimage-remove) when
    the App Center installed it from a file."""

    if entry.lock:
        return False
    if entry.packages or entry.flatpak_id or entry.catalog_id or file_appimage_id(entry):
        return True
    return bool(entry.appimage) and _inside(entry.appimage, home)


def possible_actions(entry: Entry, *, home: str = "") -> set[str]:
    """Every action this entry may be offered, before the job state is taken into account. A lock takes Reinstall and
    Remove away: the mock-up's locked row (spec 7.4) shows only "Needed by the system". Update stays. home: the
    person's home folder, where this account may remove an AppImage; without it, none."""

    if entry.tool:
        return {"open-tool"}
    if entry.kind is Kind.LIBRARY:
        return set()
    actions: set[str] = set()
    if entry.update is not None and entry.kind not in _NO_UPGRADE:  # never upgrade kernels or drivers here
        actions.add("update")
    if entry.launchers and entry.kind in (Kind.APP, Kind.WEB):   # a website in its own window opens too (round 2)
        actions.add("open")
    if not entry.lock and _can_reinstall(entry):
        actions.add("reinstall")
    if _can_remove(entry, home):
        actions.add("remove")
    return actions


_ROW_ORDER = ("update", "reinstall", "remove")
_STYLES = {"update": "tinted", "reinstall": "tinted", "remove": "tinted", "open": "suggested-action",
           "open-tool": "tinted"}


def _label(action: str, entry: Entry) -> str:
    if action == "open-tool":
        return _tool_label(entry.tool)
    return {"update": _("Update"), "reinstall": _("Reinstall"), "remove": _("Remove"), "open": _("Open")}[action]


def _running_status(action: str, percent: int | None) -> str:
    word = {"update": _("Updating…"), "reinstall": _("Reinstalling…"), "remove": _("Removing…"),
            "check-removal": _("Checking…")}.get(action, "")
    return word if percent is None or not word else f"{word} {percent}%"


def row_buttons(entry: Entry, *, busy: bool, running: tuple[str, int | None] | None = None,
                detail: bool = False, home: str = "") -> tuple[list[ButtonSpec], str]:
    """The buttons of a row and its status text. A row has no Open button; the detail page (`detail=True`) has one.
    home: as for possible_actions."""

    if running is not None:
        return [], _running_status(*running)
    actions = possible_actions(entry, home=home)
    order = (["open"] if detail else []) + list(_ROW_ORDER)
    names = ["open-tool"] if "open-tool" in actions else [a for a in order if a in actions]
    wait = _("Wait until the current job is done")
    buttons = [ButtonSpec(name, _label(name, entry), _STYLES[name], name == "open-tool" or not busy,
                          wait if busy and name != "open-tool" else "") for name in names]
    needed = entry.lock and not entry.tool and entry.kind is not Kind.LIBRARY
    return buttons, _("Needed by the system") if needed else ""


def section_title(section: str) -> str:
    titles = {"windows": _("Apps"), "background": _("Runs in the background, no window"),
              "commands": _("Terminal commands"), "web": _("Websites"), "caramos": _("CaramOS parts"),
              "session": _("Runs with your session"), "services": _("Background services"),
              "settings": _("Settings tools"), "drivers": _("Drivers and the Linux kernel"),
              "libraries": _("Libraries and shared parts"), "running": _("Most memory first")}
    return titles.get(section, section)


def _matches(entry: Entry, filter_key: str, autostart_on: set[str], running: set[str]) -> bool:
    if filter_key == "user-installed":
        return entry.origin not in (*_PREINSTALLED, Origin.UNKNOWN)
    if filter_key == "preinstalled":
        return entry.origin in _PREINSTALLED
    if filter_key == "updates":
        return entry.update is not None
    if filter_key == "autostart":
        return entry.id in autostart_on
    if filter_key == "running":
        return entry.id in running and not (entry.tab is Tab.SYSTEM and entry.kind in _NOT_ON_RUNNING_NOW)
    return True


def filter_entries(entries: list[Entry], *, tab: Tab, filter_key: str, query: str, autostart_on: set[str],
                   running: set[str], hidden: set[str]) -> list[Entry]:
    needles = [needle] if (needle := texts.fold(query).strip()) else []
    if needles:   # and the names whose keys a Vietnamese keyboard may have made the query of ("zôm": Zoom)
        needles += typed_keys.queries(query, typed_keys.starts(
            word for entry in entries for word in re.findall(r"[a-z0-9]+", texts.fold(entry.name))))
    found = []
    for entry in entries:
        # "Starts at login" and "Running" list the programs of both tabs (Running now is a page of its own).
        if (entry.tab != tab and filter_key not in BOTH_TABS) or entry.id in hidden \
                or not _matches(entry, filter_key, autostart_on, running):
            continue
        if needles:
            haystack = [texts.fold(text) for text in (entry.name, entry.explanation, *entry.packages)]
            if not any(needle in text for text in haystack for needle in needles):
                continue
        found.append(entry)
    return found


def quiet_service_ids(entries: list[Entry], units: list[Unit]) -> set[str]:
    """System-tab services none of whose units is running, enabled or failed. The page hides them until the person
    asks for stopped services too."""

    by_name = {unit.name: unit for unit in units}
    quiet: set[str] = set()
    for entry in entries:
        if entry.tab is not Tab.SYSTEM or entry.kind is not Kind.SERVICE:
            continue
        known = [by_name[name] for name in entry.units if name in by_name]
        if known and not any(visible_by_default(unit) for unit in known):
            quiet.add(entry.id)
    return quiet


def sort_entries(entries: list[Entry], key: str) -> list[Entry]:
    def by_name(entry: Entry) -> tuple[str, str]:
        return texts.fold(entry.name), entry.name

    if key == "disk":
        return sorted(entries, key=lambda e: (-e.disk_bytes, *by_name(e)))
    if key == "ram":
        return sorted(entries, key=lambda e: (e.ram_bytes is None, -(e.ram_bytes or 0), *by_name(e)))
    return sorted(entries, key=by_name)


def sort_hint(entry: Entry, key: str) -> str:
    """What a row shows at its right while the list is sorted by `key`."""

    if key == "disk":
        return texts.amount_text(entry.disk_bytes)
    if key == "ram" and entry.ram_bytes is not None:
        return f"{texts.amount_text(entry.ram_bytes)} RAM"
    return ""


def unit_status(active: str) -> tuple[str, str]:
    if active in _RUNNING_UNIT_STATES:
        return _("Running"), "success"
    if active == "failed":
        return _("Failed"), "error"
    return _("Stopped"), "dim-label"


def _sentence_end(text: str) -> str:
    return text if text.endswith((".", "!", "?")) else text + "."


def row_sentence(entry: Entry, unit_states: dict[str, str]) -> str:
    """The one line under the name: what it does, then whether its service runs or failed."""

    states = [unit_states.get(name, "") for name in entry.units]
    status = ""
    if any(state in _RUNNING_UNIT_STATES for state in states):
        status = _sentence_end(unit_status("active")[0])
    elif "failed" in states:
        status = _sentence_end(unit_status("failed")[0])
    if not status:
        return entry.explanation
    return f"{_sentence_end(entry.explanation)} {status}" if entry.explanation else status


def kind_sentence(entry: Entry) -> str:
    if entry.kind is Kind.SERVICE:
        return _("This service runs in the background, without a window. You use it through a web browser, "
                 "another app, or its configuration files.")
    if entry.kind is Kind.COMMAND:
        return _("A command you type in the Terminal.")
    if entry.kind is Kind.SESSION:
        return _("Starts by itself when you log in and works quietly in the background.")
    return ""


def failure_sentence(result: str) -> str:
    sentences = {
        "exit-code": _("It stopped with an error."),
        "signal": _("It was shut down suddenly."),
        "core-dump": _("It crashed."),
        "timeout": _("It took too long to start or stop."),
        "oom-kill": _("It ran out of memory and was stopped."),
        "start-limit-hit": _("It failed too many times in a row, so the computer stopped trying."),
        "watchdog": _("It stopped responding."),
        "resources": _("The computer could not set up what it needs to run."),
    }
    return sentences.get(result) or _("See the logs for the reason.")


def lock_sentence(reason: str) -> str:
    sentences = {
        "essential": _("The computer cannot run without it."),
        "core": _("The computer needs it to start and to work."),
        "kernel": _("This is the Linux kernel the computer uses now, or the newest one."),
        "kernel-updates": _("The computer gets new Linux kernels through it."),
        "driver": _("This is the graphics driver in use. Manage it in Driver Check."),
        # Ruling R62 locks the session packages of every desktop, so the sentence fits either one.
        "session": _("A CaramOS desktop needs it to run."),
        "caramos": _("CaramOS needs it to run and to keep itself up to date."),
        "service": _("The computer needs this service to work."),
        "autostart": _("A CaramOS desktop needs it when you log in."),
    }
    return sentences.get(reason) or _("The computer needs it to work.")


def warning_sentence(kind: str) -> str:
    """What stopping, switching off or removing something of this warning kind (protected.json "warn",
    protected.WARNINGS) does to the computer; empty for no kind or one the App Center does not know."""

    sentences = {
        "firewall": _("This computer would have no firewall."),
        "veyon": _("The teacher's computer would no longer see this computer."),
        "printing": _("This computer could no longer print."),
        "bluetooth": _("This computer could no longer use Bluetooth."),
        "modem": _("USB 3G/4G sticks would stop working on this computer."),
        "discovery": _("This computer would no longer find printers and other computers on the network by itself."),
        "memory": _("A computer with little memory could freeze when many apps are open."),
        "keyring": _("Apps would no longer remember saved passwords and logins."),
        "screen-lock": _("This computer would no longer lock the screen when you step away."),
    }
    return sentences.get(kind, "")


def service_warning(entry: Entry, verb: str) -> str:
    """The sentence to confirm before `stop` or `disable`; empty when there is nothing to warn about."""

    return warning_sentence(entry.warning) if verb in ("stop", "disable") else ""


@dataclass(frozen=True)
class ServiceControls:
    buttons: tuple[str, ...]  # ("start",), ("stop", "restart") or ()
    switch: bool  # whether the "Start with the computer" switch (enable, disable) is there
    switch_on: bool
    note: str  # why there is little or nothing to press: the lock's sentence, or that the system starts it itself
    locked: bool


def service_controls(active: str, file_state: str, lock: str) -> ServiceControls:
    """What a unit's rows offer: exactly what the root helper allows (helper.run_service, ruling R50), for the unit's
    state now. lock: the protected.Lock reason of the entry or of one of the unit's names, "" when it has none."""

    running = active in _RUNNING_UNIT_STATES
    if lock:
        start = not running and file_state in LOCKED_START_FILE_STATES
        note = f"{_sentence_end(_('Needed by the system'))} {lock_sentence(lock)}"
        return ServiceControls(("start",) if start else (), False, False, note, True)
    if file_state not in SERVICE_FILE_STATES:
        return ServiceControls((), False, False, _file_state_note(file_state), False)
    return ServiceControls(("stop", "restart") if running else ("start",), file_state in SWITCH_FILE_STATES,
                           file_state == "enabled", "", False)


def _file_state_note(file_state: str) -> str:
    """Why a unit outside SERVICE_FILE_STATES has nothing to press (ruling R63)."""

    if file_state in _STARTED_WHEN_NEEDED:
        return _("The computer starts this service when it is needed.")
    if file_state in _MASKED:
        return _("This service is switched off for good on this computer.")
    # bad, empty, or a state the App Center does not know
    return _("The computer cannot read this service's settings.")


def unit_line(active: str, since: datetime | None, now: datetime) -> tuple[str, str]:
    """A unit's state as a sentence, and the style class of its colour: "Running since 9:02 today." in green."""

    word, css = unit_status(active)
    if css == "success" and since is not None:
        return _("Running since %s.") % texts.clock_text(since, now), css
    return _sentence_end(word), css


def unit_titles(units: tuple[str, ...]) -> dict[str, str]:
    """What the page calls each unit of an entry; unit names are only in Details (spec 7.6). The one unit of an entry
    is its "Status". Several are told apart by their names without ".service" or ".timer", and a timer, which mostly
    has the name of the service it starts, says that it is a schedule."""

    if len(units) == 1:
        return {units[0]: _("Status")}
    return {unit: (_("%s (schedule)") % unit.removesuffix(".timer") if unit.endswith(".timer")
                   else unit.removesuffix(".service")) for unit in units}


def logs_title(entry: Entry, unit: str) -> str:
    """The logs dialog's title: the entry's name, and which of its units when it has several."""

    if len(entry.units) > 1 and unit in entry.units:
        return _("Logs of %(name)s: %(part)s") % {"name": entry.name, "part": unit_titles(entry.units)[unit]}
    return _("Logs of %s") % entry.name


def _day(iso: str) -> str:
    """`2026-12-04` as `4/12/2026`, in both languages; an unreadable date gives nothing."""

    try:
        day = date.fromisoformat(iso[:10])
    except ValueError:
        return ""
    return f"{day.day}/{day.month}/{day.year}"


def _source(entry: Entry) -> str:
    if entry.origin is Origin.PREINSTALLED:
        return _("Comes with CaramOS.")
    if entry.origin is Origin.UPDATE_ADDED:
        return _("Added by a CaramOS update.")
    if entry.origin is Origin.UNKNOWN:
        return _("On this computer.")
    day = _day(entry.installed_on)
    label = entry.repo_label or _("another software archive")
    if entry.origin is Origin.CATALOG:
        return _("You installed it from the App Center catalog on %s.") % day if day else \
            _("You installed it from the App Center catalog.")
    if entry.origin is Origin.FLATHUB:
        return _("You installed it from Flathub on %s.") % day if day else _("You installed it from Flathub.")
    if entry.origin is Origin.DISTRO:
        return _("You installed it from the Ubuntu software archive on %s.") % day if day else \
            _("You installed it from the Ubuntu software archive.")
    if entry.origin is Origin.CARAMOS_REPO:
        return _("You installed it from the CaramOS software archive on %s.") % day if day else \
            _("You installed it from the CaramOS software archive.")
    if entry.origin is Origin.OTHER_REPO:
        return _("You installed it from %s on %s.") % (label, day) if day else \
            _("You installed it from %s.") % label
    if entry.origin is Origin.APPIMAGE:
        return _("You added this AppImage file on %s.") % day if day else _("You added this AppImage file.")
    if entry.origin is Origin.FILE:
        return _("You installed it from a .deb file on %s.") % day if day else _("You installed it from a .deb file.")
    return _("You added this website on %s.") % day if day else _("You added this website.")


def _capital(text: str) -> str:
    return text[:1].upper() + text[1:]


def detail_facts(entry: Entry, *, last_update: datetime | None, now: datetime) -> list[tuple[str, str]]:
    """The rows of "Install details" on the detail page. A date appears only for what the person installed:
    for what came with CaramOS, or was added by an update, the date is the ISO's and says nothing."""

    facts = [(_("Source"), _source(entry))]
    version = history.display_version(entry.version)
    if version:
        facts.append((_("Version"), version))
    if entry.disk_bytes > 0:
        size = _sentence_end(_capital(texts.size_text(entry.disk_bytes)))
        if entry.flatpak_id:
            shared = _("Shared parts used by several apps are counted separately.")
            size = f"{size} {shared}"
        facts.append((_("Disk space"), size))
    if entry.ram_bytes is not None:
        facts.append((_("RAM"), _("Using %s.") % texts.ram_text(entry.ram_bytes)))
    when = texts.day_text(last_update.date(), now.date()) if last_update else _("Not updated yet.")
    facts.append((_("Last updated"), when))
    return facts


def data_fact(n_bytes: int) -> tuple[str, str]:
    """The "Your data" row of a Flatpak app or Zalo: what the app keeps in the home folder."""

    return _("Your data"), _sentence_end(_capital(texts.size_text(n_bytes)))


def details_lines(entry: Entry, versions: dict[str, str]) -> list[str]:
    """The lines of the detail page's collapsed Details part, where the technical words may be. versions: the
    installed version of each package, as far as known."""

    lines = []
    if entry.packages:
        lines.append(_("Packages: %s") % ", ".join(f"{name} {versions[name]}" if versions.get(name) else name
                                                     for name in entry.packages))
    if entry.flatpak_id:
        lines.append(_("Flatpak: %s") % entry.flatpak_id)
    if entry.appimage:
        lines.append(_("AppImage file: %s") % entry.appimage)
    if entry.units:
        lines.append(_("Units: %s") % ", ".join(entry.units))
    if entry.autostart:
        lines.append(_("Autostart files: %s") % ", ".join(entry.autostart))
    return lines


def _names_text(names: list[str]) -> str:
    shown = ", ".join(names[:_LIST_CUT])
    return shown if len(names) <= _LIST_CUT else _("%s and %d more") % (shown, len(names) - _LIST_CUT)


def package_owners(entry: Entry, entries: list[Entry]) -> dict[str, Entry]:
    """Each package of the other entries, and the entry it belongs to: what removal_dialog names the software a
    removal takes along by."""

    return {package: other for other in entries if other.id != entry.id for package in other.packages}


def _going_items(packages: list[str], owners: Mapping[str, Entry], going: Collection[str]) -> list[str]:
    """What a person calls these packages of other software: an entry by its name when all its packages go, "part of"
    it when only some of them do, and how many belong to no entry. Package names stay in Details."""

    gone = set(going)
    items: list[str] = []
    loose = 0
    for package in packages:
        other = owners.get(package)
        if other is None:
            loose += 1
            continue
        item = other.name if set(other.packages) <= gone else _("part of %s") % other.name
        if item not in items:
            items.append(item)
    if loose:
        items.append(ngettext("%d other part", "%d other parts", loose) % loose)
    return items


def _main_package(entry: Entry) -> str:
    folded = texts.fold(entry.name)
    return next((p for p in entry.packages if texts.fold(p) == folded), entry.packages[0] if entry.packages else "")


def _remains(entry: Entry, others: list[Entry], plan: RemovalPlan, category: str) -> bool:
    going = set(plan.all_packages)
    return any(category in other.categories and other.id != entry.id
               and not (other.packages and set(other.packages) <= going) for other in others)


def _refusal(entry: Entry, plan: RemovalPlan, owners: Mapping[str, Entry]) -> DialogText:
    if plan.locked:
        locked = [package for package, _reason in plan.locked]
        blocked = _names_text(_going_items(locked, owners, {*plan.all_packages, *locked}))
        body = _("Removing %s would also remove %s, which CaramOS needs to run. The App Center removes nothing, "
                 "and the computer stays as it is.") % (entry.name, blocked)
        details = "\n".join(f"{package}: {lock_sentence(reason)}" for package, reason in plan.locked)
        return DialogText(_("%s cannot be removed") % entry.name, [body], details, False)
    if plan.error == "needed":
        body = _("Other parts of the computer need %s, so the App Center removes nothing. "
                 "The computer stays as it is.") % entry.name
        return DialogText(_("%s cannot be removed") % entry.name, [body], "\n".join(plan.blockers), False)
    body = _("The App Center cannot tell yet what removing %s would take with it, so it removes nothing. "
             "Try again later.") % entry.name
    return DialogText(_("%s cannot be removed right now") % entry.name, [body], "", False)


def removal_dialog(entry: Entry, plan: RemovalPlan, entries: list[Entry], owners: Mapping[str, Entry], *,
                   unit_states: dict[str, str] | None = None,
                   launchers: tuple[str, ...] | list[str] = ()) -> DialogText:
    """The confirmation, or the refusal. `owners` maps each package of the other entries to its entry
    (package_owners): the software a removal takes along is named by its entry, and only when all of it goes. Without
    `unit_states`, a service that reports memory use counts as running. `launchers`: the launchers in
    ~/.local/share/applications that removing an AppImage of the home folder deletes too
    (useractions.appimage_launchers)."""

    if plan.locked or not plan.ok:
        return _refusal(entry, plan, owners)
    body: list[str] = []
    if unit_states is None:
        running = entry.ram_bytes is not None
    else:
        running = any(unit_states.get(name) in _RUNNING_UNIT_STATES for name in entry.units)
    if entry.units and running:
        body.append(_("%s is running and will stop when you remove it.") % entry.name)
    main = _main_package(entry)
    own = set(entry.packages)
    parts = [p for p in plan.all_packages if p != main and (p in own or p in plan.orphans)]
    dependents = [p for p in plan.removed if p not in own and p not in plan.orphans]
    if parts:   # how many, not which: package names are only in Details (spec 7.6)
        body.append(ngettext("Also removed: %(count)d part that only %(name)s uses.",
                             "Also removed: %(count)d parts that only %(name)s uses.", len(parts))
                    % {"count": len(parts), "name": entry.name})
    if dependents:
        listed = _names_text(_going_items(dependents, owners, plan.all_packages))
        body.append(_("Also removed: %s, which cannot work without %s.") % (listed, entry.name))
    if entry.origin is Origin.UPDATE_ADDED:
        body.append(_("%s was added by a CaramOS update. A later update may install it again.") % entry.name)
    # The entry's own warning, and one for each package the removal takes that has one (plan.warnings), each once.
    body.extend(dict.fromkeys(s for kind in (entry.warning, *plan.warnings) if (s := warning_sentence(kind))))
    if "WebBrowser" in entry.categories and not _remains(entry, entries, plan, "WebBrowser"):
        body.append(_("This computer would have no web browser left."))
    if "WordProcessor" in entry.categories and not _remains(entry, entries, plan, "WordProcessor"):
        body.append(_("This computer would have no office suite left."))
    if entry.packages:
        # Not "/etc": technical words only under Details (DESIGN.md); the owner saw it in the dialog on 11/12.
        body.append(_("The app's settings for the whole computer and your files in your home folder stay."))
    else:
        body.append(_("Your data in your home folder stays."))
    details = []
    if plan.all_packages:
        details.append(_("Packages: %s") % ", ".join(plan.all_packages))
    if entry.flatpak_id:
        details.append(_("Flatpak: %s") % entry.flatpak_id)
    if entry.appimage:
        details.append(_("AppImage file: %s") % entry.appimage)
    if launchers:
        details.append(ngettext("Menu launcher: %s", "Menu launchers: %s", len(launchers)) % ", ".join(launchers))
    return DialogText(_("Remove %s?") % entry.name, body, "\n".join(details), True)


_LIBRARY_SECTIONS = frozenset({"libs", "oldlibs"})


def removal_request(entry_packages: Sequence[str], packages: dict[str, Package]) -> list[str]:
    """The packages a removal asks apt for: the entry's own, without its shared libraries (section libs or oldlibs,
    with or without a component/ prefix), which other software uses. The libraries leave only as orphans of the
    removal. When every package is a library, or one is not in the database, it stays in the request."""

    names = list(entry_packages)
    kept = [name for name in names
            if name not in packages or packages[name].section.rpartition("/")[2] not in _LIBRARY_SECTIONS]
    return kept or names


def entry_removal_plan(entry: Entry, method: str, *, fake: bool, rules_file: Path, running_kernel: str,
                       read_packages: Callable[[], dict[str, Package]] = pkgdb.read_packages,
                       run: Runner = protected.apt_sim_run) -> RemovalPlan:
    """What removing the entry takes with it, for its dialog (spec 7.7). It reads the package database and runs
    apt-get -s, so the window calls it in a worker thread. An entry without packages (a Flatpak, an AppImage, a
    website) has nothing to simulate. fake (`make run`): the scan fixture's packages are not on this computer, so the
    plan removes the entry's own packages and nothing else. The lock rule is the helper's own (protected.lock_context:
    the running and the newest kernel, the session packages of every desktop), so a lock never shows only after the
    password. The catalog's own removal of a recipe, Flatpak or website app (CATALOG_REMOVALS) leaves the orphans, so
    its plan names none; a lock still refuses it. method: the catalog app's method, "" for an entry the catalog does
    not have."""

    if not entry.packages:
        return RemovalPlan((), (), (), (), "")
    if fake:
        return RemovalPlan(entry.packages, entry.packages, (), (), "")
    packages = read_packages()
    rules = load_protected(rules_file)
    plan = plan_removal(removal_request(entry.packages, packages), packages, rules,
                        lock_context(packages, rules, running_kernel), run)
    if method in CATALOG_REMOVALS:
        plan = replace(plan, orphans=(), warnings=rules.warnings(plan.removed))
    return plan


def entry_upgrade_packages(entry: Entry, apt_updates: dict[str, UpdateInfo]) -> list[str]:
    """The packages of the entry that an Update may hand the helper (updates.upgrade_packages). The Installed list, the
    entry page and the Updates page all take them from here, so the three send the same packages."""

    return [package for package in entry.packages if package in apt_updates]


# helper_actions.MAX_PACKAGES, copied because the user's session never imports the helper's modules (a test keeps the
# copies the same): the most items one batch takes.
MAX_BATCH = 2000


def _is_package_name(name: str) -> bool:
    """helper_actions.is_package_name: a name, or name:arch for a copy of another architecture."""

    base, colon, arch = name.partition(":")
    return bool(DEB_RE.fullmatch(base)) and (not colon or bool(re.fullmatch(r"[a-z0-9]+", arch)))


def updates_steps(view: updates.UpdatesView | None, *, only: Entry | None = None,
                  skip: Collection[str] = ()) -> list[tuple[str, list[str]]]:
    """The helper steps of "Update all" on the Updates page: one batch (a password, spec 7.5) of pkg-upgrade=<package>
    for every apt package, flathub-update=<id> for every system Flatpak, and recipe-reinstall=zalo-full when Zalo has
    an update. The apt packages are those of the app rows (entry_upgrade_packages, the same as the Update button of the
    entry) and the system part. A user Flatpak is no step: this account updates it without the helper
    (user_flatpak_ids). only: that entry's items only, without the system part. skip: packages the helper left out
    already (a package of `skip` is not sent again). Each value is one the helper accepts, none is twice, and a list
    longer than the batch takes is cut into several batches. [] when nothing is left: never an empty batch."""

    if view is None:
        return []
    apt_updates = updates.upgrade_packages(view)
    items: list[str] = []
    for entry, info in view.apps:
        if only is not None and entry.id != only.id:
            continue
        if info.source == "zalo":
            items.append(f"recipe-reinstall={ZALO_RECIPE}")
        elif info.source == "recipe":
            if entry.catalog_id:
                items.append(f"recipe-reinstall={entry.catalog_id}")
        elif info.source == "flatpak":
            if entry.flatpak_id and entry.flatpak_installation != "user" and is_flathub_id(entry.flatpak_id):
                items.append(f"flathub-update={entry.flatpak_id}")
        else:
            items += [f"pkg-upgrade={package}" for package in entry_upgrade_packages(entry, apt_updates)]
    if only is None:
        items += [f"pkg-upgrade={package}" for package, _old, _new in view.system]
    left = list(dict.fromkeys(item for item in items if _allowed(item, skip)))
    return [("batch", left[start:start + MAX_BATCH]) for start in range(0, len(left), MAX_BATCH)]


def _allowed(item: str, skip: Collection[str]) -> bool:
    verb, _equals, value = item.partition("=")
    if verb == "pkg-upgrade":
        return value not in skip and _is_package_name(value)
    return True


def system_steps(view: updates.UpdatesView | None, packages: Collection[str],
                 skip: Collection[str] = ()) -> list[tuple[str, list[str]]]:
    """The batch for some of the system part's packages (the "Update" of a row of its page): only packages the page
    lists, so a name that is not in view.system is never sent."""

    listed = {name for name, _old, _new in view.system} if view is not None else set()
    left = list(dict.fromkeys(f"pkg-upgrade={name}" for name in packages
                              if name in listed and name not in skip and _is_package_name(name)))
    return [("batch", left[start:start + MAX_BATCH]) for start in range(0, len(left), MAX_BATCH)]


def user_flatpak_ids(view: updates.UpdatesView | None, *, only: Entry | None = None) -> list[str]:
    """The Flatpak apps of this account with an update: the Updates page updates them itself (useractions.flatpak_user),
    after the helper's batch."""

    if view is None:
        return []
    found = [entry.flatpak_id for entry, info in view.apps
             if info.source == "flatpak" and entry.flatpak_installation == "user" and is_flathub_id(entry.flatpak_id)
             and (only is None or entry.id == only.id)]
    return list(dict.fromkeys(found))


# The helper verbs that put a Flatpak app of the system installation in place (install, update, reinstall), and the
# kinds of this account's own Flatpak job (entry_steps says "user-flatpak"; the Updates page's second part says
# "flatpak-user").
FLATPAK_PUT_VERBS = ("flathub-install", "flathub-update", "flathub-reinstall")
USER_FLATPAK_KINDS = ("user-flatpak", "flatpak-user")


def touches_flatpak_app(steps: Collection[tuple[str, list[str]]], *, flatpak_catalog_ids: Collection[str] = ()) -> bool:
    """Whether these steps (as jobs.start takes them) install, update or reinstall a Flatpak app: a flathub-install,
    flathub-update or flathub-reinstall, alone or as an item of a batch; an install of a catalog app that installs from
    Flathub (flatpak_catalog_ids); or an update or reinstall of this account's own Flatpak. A removal never does:
    the caller leaves removals out (entry_steps gives flathub-remove for a system one, and a user one only as the kind)."""

    for verb, values in steps:
        if verb in FLATPAK_PUT_VERBS or verb in USER_FLATPAK_KINDS:
            return True
        if verb == "install" and any(value in flatpak_catalog_ids for value in values):
            return True
        if verb == "batch":
            for item in values:
                item_verb, _equals, value = item.partition("=")
                if item_verb in FLATPAK_PUT_VERBS or (item_verb == "install" and value in flatpak_catalog_ids):
                    return True
    return False


def updates_mode_after(steps: Collection[tuple[str, list[str]]], *, ok: bool, removal: bool = False,
                       flatpak_catalog_ids: Collection[str] = ()) -> str:
    """The scan that follows a job: "network" after a job that worked and that updated, reinstalled or installed a
    Flatpak app (the answer kept from the last Flatpak check no longer holds, so the remote is asked again); else
    "local". A failed or cancelled job and a removal keep "local"."""

    if ok and not removal and touches_flatpak_app(steps, flatpak_catalog_ids=flatpak_catalog_ids):
        return "network"
    return "local"


def catalog_method(entry: Entry, app) -> str:
    """The catalog app's method for the entry's buttons (entry_steps), "" when the entry is no catalog app's or holds
    only a copy from another of its sources (a Flathub or Ubuntu twin, sources.py): that copy is removed, updated and
    reinstalled as any Flatpak or package is."""

    if app is None:
        return ""
    if entry.catalog_sources and app.source not in entry.catalog_sources:
        return ""
    return app.method


def _every_copy_removal(entry: Entry, plan: RemovalPlan | None, method: str) -> list[tuple[str, list[str]]]:
    """Remove of a catalog app installed from two sources (its one entry): every copy goes. The catalog's own removal
    takes its own way (a recipe, its Flathub app); a Flatpak it does not take goes with flathub-remove; packages it
    does not take (an apt app's own, an Ubuntu twin's) with pkg-remove, only as simulated."""

    steps: list[tuple[str, list[str]]] = []
    if method in CATALOG_REMOVALS:
        steps.append(("remove", [entry.catalog_id]))
    if entry.flatpak_id and method != "flatpak":
        steps.append(("flathub-remove", [entry.flatpak_id]))
    if entry.packages and (method not in CATALOG_REMOVALS or "ubuntu" in entry.catalog_sources[1:]):
        if plan is None or not plan.ok or not plan.all_packages:
            return []   # never removed blind
        steps.append(("pkg-remove", list(plan.all_packages)))
    return steps


def entry_steps(entry: Entry, action: str, *, apt_updates: dict[str, UpdateInfo], plan: RemovalPlan | None,
                method: str = "", unit: str = "", scope: str = "system") -> list[tuple[str, list[str]]] | str:
    """The helper steps of an action on an entry: update, reinstall, remove, or a service verb. A string names an
    action of the person's own account, which needs no password and no helper: "user-flatpak", "user-appimage" or
    "user-service". [] is nothing to do: no package of the entry has a newer version any more, or a removal that was
    not simulated or that the simulation refused (never removed blind).

    apt_updates: package -> the update of its row (updates.upgrade_packages: only what the helper upgrades). plan: the
    removal's simulation (entry_removal_plan). method: the catalog app's method ("recipe", "apt", "flatpak", "web",
    "preinstalled"), "" for an entry the catalog does not have. unit and scope: the unit a service verb is for."""

    if action in SERVICE_VERBS:
        return "user-service" if scope == "user" else [("service", [action, unit])]
    if action not in ("update", "reinstall", "remove"):
        raise ValueError(f"no action {action!r}")
    if entry.flatpak_id and entry.flatpak_installation == "user":
        return "user-flatpak"   # this account's own Flatpak: flatpak --user, never the helper
    if action == "update":
        source = entry.update.source if entry.update is not None else ""
        if source == "zalo":
            return [("recipe-reinstall", [ZALO_RECIPE])]
        if source == "recipe":
            # A spec recipe's install takes the newest version (recipe_updates.py).
            return [("recipe-reinstall", [entry.catalog_id])] if entry.catalog_id else []
        if source == "flatpak" and entry.flatpak_id:
            return [("flathub-update", [entry.flatpak_id])]
        packages = entry_upgrade_packages(entry, apt_updates)
        return [("pkg-upgrade", packages)] if packages else []
    if action == "reinstall":
        if method == "recipe":
            return [("recipe-reinstall", [entry.catalog_id])]
        if method == "web":
            return [("install", [entry.catalog_id])]
        if entry.flatpak_id:
            return [("flathub-reinstall", [entry.flatpak_id])]
        return [("pkg-reinstall", list(entry.packages))] if entry.packages else []
    if len(entry.catalog_sources) > 1:
        return _every_copy_removal(entry, plan, method)
    if method in CATALOG_REMOVALS:
        return [("remove", [entry.catalog_id])]
    if entry.flatpak_id:
        return [("flathub-remove", [entry.flatpak_id])]
    if entry.packages:
        return [("pkg-remove", list(plan.all_packages))] if plan is not None and plan.ok and plan.all_packages else []
    if file_appimage_id(entry):
        return [("appimage-remove", [file_appimage_id(entry)])]
    return "user-appimage" if entry.appimage else []
