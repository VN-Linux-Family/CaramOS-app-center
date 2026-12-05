"""What the Installed page decides without GTK: which buttons a row gets, the section titles, filtering and sorting,
the sentences, the facts of the detail page and the words of the removal dialog. The pages only draw the answers."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime

from . import history, texts
from .i18n import _, ngettext
from .model import Entry, Kind, Origin, Tab
from .protected import RemovalPlan
from .units import Unit, visible_by_default

FILTERS = ("all", "user-installed", "preinstalled", "updates", "autostart", "running")
SORTS = ("name", "disk", "ram")
_PREINSTALLED = (Origin.PREINSTALLED, Origin.UPDATE_ADDED)
_NO_UPGRADE = (Kind.KERNEL, Kind.DRIVER)
_RUNNING_UNIT_STATES = ("active", "reloading", "activating")
_TOOL_DESKTOP_IDS = {"update-center": "caramos-update-center.desktop", "driver-check": "caramos-driver-check.desktop"}
_LIST_CUT = 4


@dataclass(frozen=True)
class ButtonSpec:
    action: str  # "update", "reinstall", "remove", "open" or "open-tool"
    label: str
    style: str  # "tinted", "suggested-action" or "flat"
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


def _can_reinstall(entry: Entry) -> bool:
    return entry.kind not in _NO_UPGRADE and bool(entry.catalog_id or entry.flatpak_id or entry.packages)


def _can_remove(entry: Entry) -> bool:
    return not entry.lock and bool(entry.packages or entry.flatpak_id or entry.appimage or entry.catalog_id)


def possible_actions(entry: Entry) -> set[str]:
    """Every action this entry may be offered, before the job state is taken into account."""

    if entry.tool:
        return {"open-tool"}
    if entry.kind is Kind.LIBRARY:
        return set()
    actions: set[str] = set()
    if entry.update is not None and entry.kind not in _NO_UPGRADE:  # never upgrade kernels or drivers here
        actions.add("update")
    if entry.launchers and entry.kind is Kind.APP:
        actions.add("open")
    if not entry.lock and _can_reinstall(entry):
        actions.add("reinstall")
    if _can_remove(entry):
        actions.add("remove")
    return actions


_ROW_ORDER = ("update", "reinstall", "remove")
_STYLES = {"update": "tinted", "reinstall": "flat", "remove": "flat", "open": "suggested-action",
           "open-tool": "tinted"}


def _label(action: str, entry: Entry) -> str:
    if action == "open-tool":
        return _tool_label(entry.tool)
    return {"update": _("Update"), "reinstall": _("Reinstall"), "remove": _("Remove"), "open": _("Open")}[action]


def _running_status(action: str, percent: int | None) -> str:
    word = {"update": _("Updating…"), "reinstall": _("Reinstalling…"), "remove": _("Removing…")}.get(action, "")
    return word if percent is None or not word else f"{word} {percent}%"


def row_buttons(entry: Entry, *, busy: bool, running: tuple[str, int | None] | None = None,
                detail: bool = False) -> tuple[list[ButtonSpec], str]:
    """The buttons of a row and its status text. A row has no Open button; the detail page (`detail=True`) has one."""

    if running is not None:
        return [], _running_status(*running)
    actions = possible_actions(entry)
    order = (["open"] if detail else []) + list(_ROW_ORDER)
    names = ["open-tool"] if "open-tool" in actions else [a for a in order if a in actions]
    wait = _("Wait until the current job is done")
    buttons = [ButtonSpec(name, _label(name, entry), _STYLES[name], name == "open-tool" or not busy,
                          wait if busy and name != "open-tool" else "") for name in names]
    needed = entry.lock and not entry.tool and entry.kind is not Kind.LIBRARY
    return buttons, _("Needed by the system") if needed else ""


def section_title(section: str) -> str:
    titles = {"windows": _("With a window"), "background": _("Runs in the background, no window"),
              "commands": _("Terminal commands"), "web": _("Websites"), "caramos": _("CaramOS parts"),
              "session": _("Runs with your session"), "services": _("Background services"),
              "settings": _("Settings tools"), "drivers": _("Drivers and the Linux kernel"),
              "libraries": _("Libraries and shared parts")}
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
        return entry.id in running
    return True


def filter_entries(entries: list[Entry], *, tab: Tab, filter_key: str, query: str, autostart_on: set[str],
                   running: set[str], hidden: set[str]) -> list[Entry]:
    needle = texts.fold(query).strip()
    found = []
    for entry in entries:
        if entry.tab != tab or entry.id in hidden or not _matches(entry, filter_key, autostart_on, running):
            continue
        if needle:
            haystack = [entry.name, entry.explanation, *entry.packages]
            if not any(needle in texts.fold(text) for text in haystack):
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
        "resources": _("The computer did not have enough room to run it."),
    }
    return sentences.get(result) or _("See the logs for the reason.")


def lock_sentence(reason: str) -> str:
    sentences = {
        "essential": _("The computer cannot run without it."),
        "core": _("The computer needs it to start and to work."),
        "kernel": _("This is the Linux kernel the computer uses now, or the newest one."),
        "driver": _("This is the graphics driver in use. Manage it in Driver Check."),
        "session": _("Your desktop needs it to run."),
        "caramos": _("CaramOS needs it to run and to keep itself up to date."),
        "service": _("The computer needs this service to work."),
        "autostart": _("Your desktop needs it when you log in."),
    }
    return sentences.get(reason) or _("The computer needs it to work.")


def service_warning(entry: Entry, verb: str) -> str:
    """The sentence to confirm before `stop` or `disable`; empty when there is nothing to warn about."""

    if verb not in ("stop", "disable"):
        return ""
    if entry.warning == "firewall":
        return _("This computer would have no firewall.")
    if entry.warning == "veyon":
        return _("The teacher's computer would no longer see this computer.")
    return ""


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
    return _("You added this website on %s.") % day if day else _("You added this website.")


def _capital(text: str) -> str:
    return text[:1].upper() + text[1:]


def detail_facts(entry: Entry, *, last_update: datetime | None, now: datetime) -> list[tuple[str, str]]:
    """The rows of "On this computer" on the detail page. A date appears only for what the person installed:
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


def _names_text(names: list[str]) -> str:
    shown = ", ".join(names[:_LIST_CUT])
    return shown if len(names) <= _LIST_CUT else _("%s and %d more") % (shown, len(names) - _LIST_CUT)


def _friendly(packages: list[str], names: dict[str, str]) -> list[str]:
    seen: list[str] = []
    for package in packages:
        name = names.get(package, package)
        if name not in seen:
            seen.append(name)
    return seen


def _main_package(entry: Entry) -> str:
    folded = texts.fold(entry.name)
    return next((p for p in entry.packages if texts.fold(p) == folded), entry.packages[0] if entry.packages else "")


def _remains(entry: Entry, others: list[Entry], plan: RemovalPlan, category: str) -> bool:
    going = set(plan.all_packages)
    return any(category in other.categories and other.id != entry.id
               and not (other.packages and set(other.packages) <= going) for other in others)


def _refusal(entry: Entry, plan: RemovalPlan, names: dict[str, str]) -> DialogText:
    if plan.locked:
        blocked = _names_text(_friendly([package for package, _reason in plan.locked], names))
        body = _("Removing %s would also remove %s, which CaramOS needs to run. The App Center removes nothing, "
                 "and the computer stays as it is.") % (entry.name, blocked)
        details = "\n".join(f"{package}: {lock_sentence(reason)}" for package, reason in plan.locked)
        return DialogText(_("%s cannot be removed") % entry.name, [body], details, False)
    body = _("The App Center cannot tell yet what removing %s would take with it, so it removes nothing. "
             "Try again later.") % entry.name
    return DialogText(_("%s cannot be removed right now") % entry.name, [body], "", False)


def removal_dialog(entry: Entry, plan: RemovalPlan, entries: list[Entry], names: dict[str, str], *,
                   unit_states: dict[str, str] | None = None) -> DialogText:
    """The confirmation, or the refusal. `names` maps a package to the name a person knows it by. Without
    `unit_states`, a service that reports memory use counts as running."""

    if plan.locked or not plan.ok:
        return _refusal(entry, plan, names)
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
    if parts:
        listed = _names_text(_friendly(parts, names))
        body.append(ngettext("Also removed: %(parts)s. Only %(name)s uses this part.",
                             "Also removed: %(parts)s. Only %(name)s uses these parts.", len(parts))
                    % {"parts": listed, "name": entry.name})
    if dependents:
        listed = _names_text(_friendly(dependents, names))
        body.append(_("Also removed: %s, which cannot work without %s.") % (listed, entry.name))
    if entry.origin is Origin.UPDATE_ADDED:
        body.append(_("%s was added by a CaramOS update. A later update may install it again.") % entry.name)
    warning = service_warning(entry, "disable")
    if warning:
        body.append(warning)
    if "WebBrowser" in entry.categories and not _remains(entry, entries, plan, "WebBrowser"):
        body.append(_("This computer would have no web browser left."))
    if "WordProcessor" in entry.categories and not _remains(entry, entries, plan, "WordProcessor"):
        body.append(_("This computer would have no office suite left."))
    if entry.packages:
        body.append(_("Configuration files in /etc and your data in your home folder stay."))
    else:
        body.append(_("Your data in your home folder stays."))
    details = []
    if plan.all_packages:
        details.append(_("Packages: %s") % ", ".join(plan.all_packages))
    if entry.flatpak_id:
        details.append(_("Flatpak: %s") % entry.flatpak_id)
    if entry.appimage:
        details.append(_("AppImage file: %s") % entry.appimage)
    return DialogText(_("Remove %s?") % entry.name, body, "\n".join(details), True)
