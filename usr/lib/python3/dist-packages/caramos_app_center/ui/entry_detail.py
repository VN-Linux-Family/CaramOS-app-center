"""The page of an entry of Installed (spec 7.4): what it is and does, what it takes on this computer, its services
with exactly what the root helper allows, its start-at-login switches, and the technical details, collapsed.

rowmodel.py decides the words and what each service offers; this file draws them. What the computer has to be asked
is read in threads when the page opens and after each change: the services' state now with protected.json (until
both are read, a service offers nothing it might have to take back), and the last update, the versions and the size
of the person's data. An answer that comes after the page was closed is dropped. The window does what the buttons
ask (window.py) and calls set_job and update when a job or a new scan changes what the page shows.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from gi.repository import Adw, Gtk

from ..i18n import _, ngettext

from .. import flatpak_info, history, pkgdb, rowmodel, useractions
from ..catalog import data_dir
from ..desktop_files import AutostartItem
from ..model import Entry
from ..protected import Protected, ProtectedError, load_protected
from ..useractions import UnitDetails
from . import dialogs
from .common import background, boxed_list, clamp, label, page_box, page_title, paragraph, scrolled, secondary, section
from .installed import entry_icon

ICON_SIZE = 64
# Below this width of the page the buttons go under the name instead of beside it.
NARROW_WIDTH = 600
# The lock of every service and start-at-login file while protected.json cannot be read: nothing is offered beyond
# what the helper allows a locked unit (fail closed).
UNREADABLE = "unreadable"


@dataclass(frozen=True)
class Facts:
    """What the page reads about the entry besides the scan."""

    last_update: datetime | None
    versions: dict[str, str]  # package -> installed version
    data_bytes: int | None  # what a Flatpak app or Zalo keeps in the home folder; None leaves the row out


def read_facts(entry: Entry, home: Path) -> Facts:
    """In a worker thread: when the entry was last updated, its packages' versions and the size of the person's
    data."""

    packages = pkgdb.read_packages() if entry.packages else {}
    versions = {name: packages[name].version for name in entry.packages if name in packages}
    apt_events = pkgdb.read_apt_history() if entry.packages else []
    flatpak_events = flatpak_info.read_history() if entry.flatpak_id else []
    last = history.last_update_of(entry, apt_events, flatpak_events, history.read_records())
    return Facts(last, versions, useractions.data_size(entry, home))


def _service_words() -> dict[str, str]:
    return {"start": _("Start"), "stop": _("Stop"), "restart": _("Restart")}


class EntryDetailPage(Adw.NavigationPage):
    def __init__(self, entry: Entry, *, inventory, on_action: Callable[[str], None],
                 on_service: Callable[[str, str, str], None], on_autostart: Callable[[AutostartItem, bool], None],
                 on_logs: Callable[[str, str], None]) -> None:
        """inventory: the scan the entry comes from (its units and start-at-login files). on_action(action) for the
        buttons beside the name (update, reinstall, remove, open, open-tool) and Report this app (report);
        on_service(verb, unit, scope) for start, stop, restart, enable and disable, once the person agreed to a warning;
        on_autostart(item, enabled) for a start-at-login switch; on_logs(unit, scope) for View logs."""

        super().__init__(title=entry.name)
        self.entry = entry
        self.inventory = inventory
        self._on_action = on_action
        self._on_service = on_service
        self._on_autostart = on_autostart
        self._on_logs = on_logs
        # Whether the services' state with protected.json, and the facts, were read since the page opened.
        self.units_read = False
        self.facts_read = False
        self._details: dict[str, UnitDetails] = {}
        self._protected: Protected | None = None
        self._facts = Facts(None, {}, None)
        self._busy = False
        self._running: tuple[str, int | None] | None = None
        self._unit = ""
        # unit -> the position the person put its "Start with the computer" switch in, shown until the computer is
        # read again after that job (a redraw meanwhile would put the switch back where it was)
        self._wanted: dict[str, bool] = {}
        self._expander: Adw.ExpanderRow | None = None
        # Each read gets a number: only the newest one's answer is shown.
        self._unit_reads = 0
        self._fact_reads = 0
        self._gone = False
        self.connect("hidden", self._on_hidden)
        self._index()

        self.header = Gtk.Box(spacing=16)
        self.facts_slot = Adw.Bin()
        self.service_slot = Adw.Bin()
        self.autostart_slot = Adw.Bin()
        self.details_slot = Adw.Bin()
        box = page_box()
        for part in (self.header, self.facts_slot, self.service_slot, self.autostart_slot, self.details_slot):
            box.append(part)
        from .report import report_button

        box.append(report_button(lambda: self._on_action("report")))   # Report this app (ui/report.py)
        view = Adw.ToolbarView(content=scrolled(clamp(box)))
        view.add_top_bar(Adw.HeaderBar())
        # The page's own width decides where its buttons go (the sidebar takes a part of the window).
        breakpoints = Adw.BreakpointBin(width_request=360, height_request=200, child=view)
        narrow = Adw.Breakpoint.new(Adw.BreakpointCondition.parse(f"max-width: {NARROW_WIDTH}sp"))
        narrow.add_setter(self.header, "orientation", Gtk.Orientation.VERTICAL)
        breakpoints.add_breakpoint(narrow)
        self.set_child(breakpoints)
        self._draw()
        self.refresh_units()
        self._read_facts()

    # What the window tells the page ----------------------------------------------------------

    def update(self, entry: Entry, inventory) -> None:
        """A new scan: the entry as it is now, drawn in place (the page stays where it is scrolled to), and the
        computer read again."""

        self.entry, self.inventory = entry, inventory
        self.set_title(entry.name)
        self._index()
        self._draw()
        self.refresh_units()
        self._read_facts()

    def set_job(self, *, busy: bool, running: tuple[str, int | None] | None, unit: str) -> None:
        """The window's job as this page shows it. busy: a job runs, so every button waits. running: the update,
        reinstall or removal of this entry and its percent (None when unknown), shown instead of the buttons. unit: the
        unit of this entry a service job works on, which shows a spinner instead of its buttons; when that job ends,
        the page reads the services again."""

        header = (busy, running) != (self._busy, self._running)
        services = (busy, unit) != (self._busy, self._unit)
        ended = bool(self._unit) and not unit
        self._busy, self._running, self._unit = busy, running, unit
        if header:
            self._draw_header()
        if services:
            self._draw_services()
        if ended:
            self.refresh_units()

    def refresh_units(self) -> None:
        """Read each unit's state now (useractions.unit_details) and protected.json, in a thread."""

        self._unit_reads += 1
        token = self._unit_reads
        scopes = {name: self._scope(name) for name in self.entry.units}
        path = data_dir() / "protected.json"

        def work() -> tuple[Protected | None, dict[str, UnitDetails]]:
            try:
                protected = load_protected(path)
            except ProtectedError:
                protected = None
            return protected, {name: useractions.unit_details(name, scope) for name, scope in scopes.items()}

        def done(found, error: Exception | None) -> None:
            if token != self._unit_reads or not self._alive():
                return
            self._protected, self._details = found if error is None else (None, {})
            self.units_read = True
            self._wanted = {name: on for name, on in self._wanted.items() if name == self._unit}
            self._draw_services()
            self._draw_autostart()

        background(work, done)

    def unit_states(self) -> dict[str, str]:
        """Each unit's ActiveState as the page knows it: read when it opened, else the scan's."""

        return {name: self._state(name)[0] for name in self.entry.units}

    # Reading -----------------------------------------------------------------------------------

    def _read_facts(self) -> None:
        self._fact_reads += 1
        token = self._fact_reads
        entry, home = self.entry, Path.home()

        def done(facts: Facts | None, error: Exception | None) -> None:
            if token != self._fact_reads or not self._alive():
                return
            self._facts = facts if error is None and facts is not None else Facts(None, {}, None)
            self.facts_read = True
            self._draw_facts()
            self._draw_details()

        background(lambda: read_facts(entry, home), done)

    def _on_hidden(self, _page) -> None:
        self._gone = True

    def _alive(self) -> bool:
        return not self._gone and self.get_root() is not None

    def _index(self) -> None:
        self._units = {unit.name: unit for unit in self.inventory.units}
        self._autostart = {item.file_name: item for item in self.inventory.autostart}

    def _scope(self, name: str) -> str:
        unit = self._units.get(name)
        return unit.scope if unit is not None and unit.scope in useractions.SCOPES else "system"

    def _state(self, name: str) -> tuple[str, str, datetime | None, str, str]:
        """A unit's ActiveState, UnitFileState, since when it runs, Result and own name (Id): systemctl's answer when
        the page got one, else the scan's."""

        details = self._details.get(name)
        if details is not None and (details.active or details.file_state):
            return details.active, details.file_state, details.since, details.result, details.unit_id
        scanned = self._units.get(name)
        if scanned is not None:
            return scanned.active, scanned.file_state, scanned.since, scanned.result, ""
        return "", "", None, "", ""

    def _lock(self, unit: str, unit_id: str) -> str:
        """The unit's lock: the entry's own, or protected.json's for the unit's name or its own name (systemd's Id),
        as the helper finds it; "" when it has none. Its other aliases do not count."""

        if self.entry.lock:
            return self.entry.lock
        if self._protected is None:
            return UNREADABLE
        for name in (unit, unit_id):
            if not name:
                continue
            lock = self._protected.service_lock(name)
            if lock is not None:
                return lock.reason
        return ""

    def _autostart_locked(self, file_name: str) -> bool:
        if self.entry.lock or self._protected is None:
            return True
        return self._protected.autostart_lock(file_name) is not None

    # Drawing -----------------------------------------------------------------------------------

    def _draw(self) -> None:
        self._draw_header()
        self._draw_facts()
        self._draw_services()
        self._draw_autostart()
        self._draw_details()

    @staticmethod
    def _fill(slot: Adw.Bin, child: Gtk.Widget | None) -> None:
        slot.set_child(child)
        slot.set_visible(child is not None)   # an empty part takes no room between the others

    def _draw_header(self) -> None:
        child = self.header.get_first_child()
        while child is not None:
            self.header.remove(child)
            child = self.header.get_first_child()
        entry = self.entry
        top = Gtk.Box(spacing=16, hexpand=True)
        icon = entry_icon(entry, ICON_SIZE)
        icon.set_valign(Gtk.Align.START)
        top.append(icon)
        texts = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4, valign=Gtk.Align.CENTER, hexpand=True)
        texts.append(page_title(entry.name))
        if entry.explanation:
            texts.append(paragraph(label(entry.explanation, "paragraph")))
        kind = rowmodel.kind_sentence(entry)
        if kind:
            texts.append(secondary(kind))
        top.append(texts)
        self.header.append(top)
        buttons, status = rowmodel.row_buttons(entry, busy=self._busy, running=self._running, detail=True,
                                               home=str(Path.home()))
        controls = Gtk.Box(spacing=12, valign=Gtk.Align.START)
        if status:
            controls.append(secondary(status, wrap=False))
        for spec in buttons:
            controls.append(self._button(spec.label, spec.style, spec.sensitive, spec.tooltip, entry.name,
                                         lambda action=spec.action: self._on_action(action)))
        if controls.get_first_child() is not None:
            self.header.append(controls)

    def _draw_facts(self) -> None:
        facts = rowmodel.detail_facts(self.entry, last_update=self._facts.last_update, now=datetime.now())
        if not self.facts_read:
            # Until the history is read, "Not updated yet" may be wrong.
            facts = [fact for fact in facts if fact[0] != _("Last updated")]
        elif self._facts.data_bytes is not None:
            later = (_("RAM"), _("Last updated"))
            index = next((i for i, (title, _value) in enumerate(facts) if title in later), len(facts))
            facts.insert(index, rowmodel.data_fact(self._facts.data_bytes))
        listbox = boxed_list()
        for title, value in facts:
            row = Adw.ActionRow(title=title, subtitle=value, use_markup=False)
            row.add_css_class("property")
            listbox.append(row)
        self._fill(self.facts_slot, section(_("Install details"), listbox))

    def _draw_services(self) -> None:
        names = self.entry.units
        if not names:
            self._fill(self.service_slot, None)
            return
        lists = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        titles = rowmodel.unit_titles(names)
        for name in names:
            lists.append(self._unit_list(name, titles[name]))
        self._fill(self.service_slot, section(ngettext("Service", "Services", len(names)), lists))

    def _unit_list(self, name: str, title: str) -> Gtk.ListBox:
        """A unit's rows: its state with its buttons, the "Start with the computer" switch, and its logs. title: what
        the page calls the unit ("Status" when it is the entry's only one); its name is only in Details."""

        scope = self._scope(name)
        # What screen readers hear a button is about: the entry, and which of its units when it has several.
        about = self.entry.name if len(self.entry.units) == 1 else f"{self.entry.name}, {title}"
        active, file_state, since, result, unit_id = self._state(name)
        controls = rowmodel.service_controls(active, file_state, self._lock(name, unit_id)) if self.units_read \
            else None
        listbox = boxed_list()
        row = Gtk.ListBoxRow(activatable=False)
        row.add_css_class("app-row")
        box = Gtk.Box(spacing=12)
        column = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2, valign=Gtk.Align.CENTER, hexpand=True)
        column.append(label(title))   # in the weight of the rows under it, "Start with the computer" and "Logs"
        line, css = rowmodel.unit_line(active, since, datetime.now())
        column.append(label(line, css))
        if css == "error":
            column.append(secondary(rowmodel.failure_sentence(result)))
        if controls is not None and controls.note:
            column.append(secondary(controls.note))
        box.append(column)
        if name == self._unit:
            box.append(Gtk.Spinner(spinning=True, valign=Gtk.Align.CENTER))
        elif controls is not None:
            words = _service_words()
            wait = _("Wait until the current job is done") if self._busy else ""
            for verb in controls.buttons:
                box.append(self._button(words[verb], "tinted", not self._busy, wait, about,
                                        lambda verb=verb: self._ask(verb, name, scope)))
        row.set_child(box)
        listbox.append(row)
        if controls is not None and controls.switch:
            listbox.append(self._switch_row(name, scope, controls.switch_on))
        listbox.append(self._logs_row(name, scope, about))
        return listbox

    def _switch_row(self, name: str, scope: str, on: bool) -> Adw.SwitchRow:
        row = Adw.SwitchRow(title=_("Start with the computer"), active=self._wanted.get(name, on), use_markup=False,
                            sensitive=not self._busy)
        quiet = [False]   # while a declined switch-off puts the switch back

        def put_back() -> None:
            quiet[0] = True
            row.set_active(True)
            quiet[0] = False

        def toggled(*_args) -> None:
            if quiet[0]:
                return
            if row.get_active():
                self._service("enable", name, scope)
            else:
                self._ask("disable", name, scope, undo=put_back)

        row.connect("notify::active", toggled)
        return row

    def _logs_row(self, name: str, scope: str, about: str) -> Adw.ActionRow:
        row = Adw.ActionRow(title=_("Logs"), use_markup=False)
        row.add_suffix(self._button(_("View logs"), "tinted", True, "", about, lambda: self._on_logs(name, scope)))
        return row

    def _ask(self, verb: str, unit: str, scope: str, undo: Callable[[], None] | None = None) -> None:
        """Stop and switching off ask first when they leave the computer less protected (rowmodel.service_warning);
        undo puts a switch back when the person says no."""

        warning = rowmodel.service_warning(self.entry, verb)
        if not warning:
            self._service(verb, unit, scope)
            return
        if verb == "stop":
            heading, answer = _("Stop %s?") % self.entry.name, _("Stop")
        else:
            heading, answer = _("Do not start %s with the computer?") % self.entry.name, _("Turn off")

        def answered(yes: bool) -> None:
            if yes:
                self._service(verb, unit, scope)
            elif undo is not None:
                undo()

        dialogs.confirm(self, heading, warning, verb, answer, answered)

    def _service(self, verb: str, unit: str, scope: str) -> None:
        if verb in ("enable", "disable"):
            self._wanted[unit] = verb == "enable"
        self._on_service(verb, unit, scope)

    def _draw_autostart(self) -> None:
        items = [self._autostart[name] for name in self.entry.autostart if name in self._autostart]
        if not items:
            self._fill(self.autostart_slot, None)
            return
        listbox = boxed_list()
        for item in items:
            row = Adw.SwitchRow(title=item.name or item.file_name, active=item.enabled, use_markup=False)
            locked = self.units_read and self._autostart_locked(item.file_name)
            if locked:
                row.set_subtitle(_("Needed by the system"))
            # Until protected.json is read, any switch may be one the system needs.
            row.set_sensitive(self.units_read and not locked)
            row.connect("notify::active",
                        lambda switch, _pspec, item=item: self._on_autostart(item, switch.get_active()))
            listbox.append(row)
        self._fill(self.autostart_slot, section(_("Starts at login"), listbox))

    def _draw_details(self) -> None:
        """How to use it (addresses, configuration files) and the technical names, in a collapsed "Details"."""

        lines = rowmodel.details_lines(self.entry, self._facts.versions)
        if not lines and not self.entry.usage:
            self._fill(self.details_slot, None)
            self._expander = None
            return
        expanded = self._expander.get_expanded() if self._expander is not None else False
        self._expander = Adw.ExpanderRow(title=_("Details"), use_markup=False, expanded=expanded)
        if self.entry.usage:
            self._expander.add_row(self._text_row(paragraph(label(self.entry.usage, "paragraph"))))
        if lines:
            text = label("\n".join(lines), "monospace", "details-text")
            text.set_selectable(True)
            self._expander.add_row(self._text_row(text))
        listbox = boxed_list()
        listbox.append(self._expander)
        self._fill(self.details_slot, listbox)

    @staticmethod
    def _text_row(child: Gtk.Widget) -> Gtk.ListBoxRow:
        row = Gtk.ListBoxRow(activatable=False, child=child)
        row.add_css_class("text-row")
        return row

    @staticmethod
    def _button(text: str, style: str, sensitive: bool, tooltip: str, about: str,
                on_clicked: Callable[[], None]) -> Gtk.Button:
        """A button of the page; screen readers hear what it is about ("Stop, nginx")."""

        button = Gtk.Button(label=text, valign=Gtk.Align.CENTER, sensitive=sensitive)
        button.add_css_class(style)
        if tooltip:
            button.set_tooltip_text(tooltip)
        button.update_property([Gtk.AccessibleProperty.LABEL], [f"{text}, {about}"])
        button.connect("clicked", lambda _button: on_clicked())
        return button
