"""Installed (spec 7.4): what is on this computer, in two tabs, "Your apps" and "System", with filters, sorts and a
search box. One row per thing a person recognises (model.Entry); rowmodel.py decides the buttons, the sentences, the
filters and the sorts, and this file only draws them. The libraries have one row with a count and a View button; the
list behind it is a Gtk.ListView, because a computer has a thousand of them.

The page is the root of its own NavigationView, so the entry page can be pushed on it. The scan is the store's
(inventory_store.py): opening the section and Refresh ask it for one with the memory in use, nothing scans by itself.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from gi.repository import Adw, Gio, GLib, GObject, Gtk

from ..i18n import _, ngettext

from .. import desktop_files, rowmodel, texts
from ..model import SECTIONS, Entry, Kind, Tab
from .common import (Preedit, boxed_list, clamp, label, page_box, quiet_while_open, scrolled, secondary, section,
                     set_theme_icon, themed_image, with_entry_source)

ICON_SIZE = 40
# Below this width of the page the buttons of a row fold into one menu button (spec 7.4).
COMPACT_WIDTH = 720
_KIND_ICONS = {Kind.SERVICE: "system-run", Kind.COMMAND: "utilities-terminal", Kind.WEB: "web-browser",
               Kind.SESSION: "system-run", Kind.SETTINGS: "preferences-system", Kind.KERNEL: "computer",
               Kind.DRIVER: "video-display", Kind.COMPONENT: "caramos-logo", Kind.LIBRARY: "package-x-generic"}


def _filter_names() -> dict[str, str]:
    # "Starts at login" and "Running" have their own pages in the sidebar (Startup apps, Running now).
    return {"all": _("All"), "user-installed": _("Installed by you"), "preinstalled": _("Included with CaramOS"),
            "updates": _("Updates available")}


# How the sidebar's sections show the list: the tab, the filter that is fixed (None: the menu's), and the title.
MODES = {"installed": (Tab.YOURS, None), "system": (Tab.SYSTEM, None), "running": (Tab.YOURS, "running")}


def _mode_title(mode: str) -> str:
    return {"installed": _("Installed"), "system": _("System parts"), "running": _("Running now")}[mode]


def _sort_names() -> dict[str, str]:
    return {"name": _("Name"), "disk": _("Disk space"), "ram": _("RAM in use")}


def entry_icon(entry: Entry, size: int = ICON_SIZE) -> Gtk.Image:
    """The entry's own icon: a file, or a name of the icon theme; a plain one of its kind when it has none."""

    image = Gtk.Image(valign=Gtk.Align.CENTER)
    image.set_pixel_size(size)
    image.add_css_class("app-icon")
    set_entry_icon(image, entry)
    return image


def set_entry_icon(image: Gtk.Image, entry: Entry) -> None:
    if entry.icon.startswith("/") and Path(entry.icon).is_file():
        image.set_from_file(entry.icon)
        return
    names = [entry.icon] if entry.icon and not entry.icon.startswith("/") else []
    names += [_KIND_ICONS.get(entry.kind, "application-x-executable"), "application-x-executable"]
    set_theme_icon(image, *names)


def _status_button(text: str, on_clicked: Callable[[], None]) -> Gtk.Button:
    button = Gtk.Button(label=text, halign=Gtk.Align.CENTER)
    button.add_css_class("pill")
    button.add_css_class("suggested-action")
    button.connect("clicked", lambda _button: on_clicked())
    return button


def _action_button(spec: rowmodel.ButtonSpec, entry: Entry, on_action: Callable[[str], None]) -> Gtk.Button:
    button = Gtk.Button(label=spec.label, valign=Gtk.Align.CENTER, sensitive=spec.sensitive)
    button.add_css_class(spec.style)
    if spec.tooltip:
        button.set_tooltip_text(spec.tooltip)
    button.update_property([Gtk.AccessibleProperty.LABEL], [f"{spec.label}, {entry.name}"])
    button.connect("clicked", lambda _button: on_action(spec.action))
    return button


class EntryRow(Gtk.ListBoxRow):
    """An entry of the list: icon, name and one sentence, what the list is sorted by at the right, then its buttons or
    a few words in their place. Activating the row (outside the buttons) opens the entry."""

    def __init__(self, entry: Entry, buttons: list[rowmodel.ButtonSpec], status: str, hint: str, *,
                 sentence: str | None = None, on_action: Callable[[Entry, str], None] | None = None,
                 compact: bool = False) -> None:
        super().__init__(activatable=True)
        self.entry = entry
        self.buttons = buttons
        self.status = status
        self.hint = hint
        self.compact = compact
        self._on_action = on_action or (lambda _entry, _action: None)
        self.add_css_class("app-row")
        self.box = Gtk.Box(spacing=12)
        self.box.append(entry_icon(entry))
        column = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2, valign=Gtk.Align.CENTER, hexpand=True)
        column.append(label(entry.name, "row-title", lines=1))
        sentence = entry.explanation if sentence is None else sentence
        if sentence:
            column.append(secondary(sentence, lines=2))
        self.box.append(column)
        self.controls: Gtk.Widget | None = None
        self._build_controls()
        self.set_child(self.box)
        self.update_property([Gtk.AccessibleProperty.LABEL], [f"{entry.name}. {sentence}".strip()])

    def set_buttons(self, buttons: list[rowmodel.ButtonSpec], status: str) -> None:
        self.buttons, self.status = buttons, status
        self._build_controls()

    def set_compact(self, compact: bool) -> None:
        if compact != self.compact:
            self.compact = compact
            self._build_controls()

    def _act(self, action: str) -> None:
        self._on_action(self.entry, action)

    def _build_controls(self) -> None:
        if self.controls is not None:
            self.box.remove(self.controls)
        controls = Gtk.Box(spacing=12, valign=Gtk.Align.CENTER)
        if self.hint:
            controls.append(secondary(self.hint, wrap=False, xalign=1.0))
        if self.status:
            controls.append(secondary(self.status, wrap=False, xalign=1.0))
        if self.compact and len(self.buttons) > 1:
            controls.append(self._menu_button())
        else:
            for spec in self.buttons:
                controls.append(_action_button(spec, self.entry, self._act))
        self.controls = controls
        self.box.append(controls)

    def _menu_button(self) -> Gtk.MenuButton:
        popover = Gtk.Popover()
        column = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
        for spec in self.buttons:
            button = Gtk.Button(label=spec.label, sensitive=spec.sensitive)
            button.add_css_class("flat")
            button.get_child().set_halign(Gtk.Align.START)
            if spec.tooltip:
                button.set_tooltip_text(spec.tooltip)
            button.connect("clicked", lambda _button, action=spec.action: (popover.popdown(), self._act(action)))
            column.append(button)
        popover.set_child(column)
        menu = Gtk.MenuButton(icon_name="view-more-symbolic", popover=popover, valign=Gtk.Align.CENTER,
                              tooltip_text=_("Actions for %s") % self.entry.name)
        menu.add_css_class("flat")
        menu.update_property([Gtk.AccessibleProperty.LABEL], [_("Actions for %s") % self.entry.name])
        return quiet_while_open(menu)


class _LibraryItem(GObject.Object):
    """What the libraries' Gtk.ListView holds: the entry and its accent-free text to search."""

    def __init__(self, entry: Entry, hint: str) -> None:
        super().__init__()
        self.entry = entry
        self.hint = hint
        self.text = texts.fold(" ".join((entry.name, entry.explanation, *entry.packages)))


class LibrariesPage(Adw.NavigationPage):
    """Libraries and shared parts: a searchable list with no buttons. Activating a row opens the entry."""

    def __init__(self, entries: list[Entry], *, on_open_entry: Callable[[Entry], None] | None = None,
                 sort_key: str = "name") -> None:
        super().__init__(title=rowmodel.section_title("libraries"), tag="libraries")
        self._on_open = on_open_entry or (lambda _entry: None)
        store = Gio.ListStore.new(_LibraryItem)
        store.splice(0, 0, [_LibraryItem(entry, rowmodel.sort_hint(entry, sort_key)) for entry in entries])
        self._needle = ""
        self._silent = False   # while search() sets the entry's text, whose own signal must not search again
        self.model = Gtk.FilterListModel(model=store, filter=Gtk.CustomFilter.new(self._matches))
        factory = Gtk.SignalListItemFactory()
        factory.connect("setup", self._setup)
        factory.connect("bind", self._bind)
        self.listview = Gtk.ListView(model=Gtk.NoSelection(model=self.model), factory=factory,
                                     single_click_activate=True)
        self.listview.add_css_class("rich-list")
        self.listview.connect("activate", lambda _view, position: self.activate_row(position))
        self.entry = Gtk.SearchEntry(hexpand=True, placeholder_text=_("Search here, accents are optional"))
        self.entry.update_property([Gtk.AccessibleProperty.LABEL], [_("Search libraries")])
        self.entry.connect("search-changed", self._on_typed)
        # The word Lotus still holds in the box counts as typed, after the same wait as a change of the text.
        self.preedit = Preedit(self.entry, self._on_typed, wait=self.entry.get_search_delay())
        card = Gtk.ScrolledWindow(hscrollbar_policy=Gtk.PolicyType.NEVER, vexpand=True, child=self.listview)
        card.add_css_class("card")
        body = page_box()
        body.set_vexpand(True)
        body.set_spacing(12)
        body.append(self.entry)
        body.append(card)
        header = Adw.HeaderBar()
        view = Adw.ToolbarView(content=clamp(body))
        view.add_top_bar(header)
        self.set_child(view)

    def _on_typed(self, *_args) -> None:
        """The box's text or the word held in it changed: the list shows what the box shows. The box is not written to:
        the word would be in it twice, as text and as the preedit."""

        if self._silent:
            return
        needle = texts.fold(self.preedit.shown_text()).strip()
        if needle != self._needle:
            self._needle = needle
            self.model.get_filter().changed(Gtk.FilterChange.DIFFERENT)

    def _matches(self, item: _LibraryItem) -> bool:
        return self._needle in item.text

    def search(self, text: str) -> None:
        self._needle = texts.fold(text).strip()
        if self.entry.get_text() != text:
            self._silent = True
            self.entry.set_text(text)
            self._silent = False
        self.model.get_filter().changed(Gtk.FilterChange.DIFFERENT)

    def visible_count(self) -> int:
        return self.model.get_n_items()

    def activate_row(self, position: int) -> None:
        item = self.model.get_item(position)
        if item is not None:
            self._on_open(item.entry)

    @staticmethod
    def _setup(_factory, list_item) -> None:
        box = Gtk.Box(spacing=12)
        icon = Gtk.Image(valign=Gtk.Align.CENTER)
        icon.set_pixel_size(32)
        box.append(icon)
        column = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2, valign=Gtk.Align.CENTER, hexpand=True)
        column.append(label("", "row-title", lines=1))
        column.append(secondary("", lines=1))
        box.append(column)
        box.append(secondary("", wrap=False, xalign=1.0))
        list_item.set_child(box)

    @staticmethod
    def _bind(_factory, list_item) -> None:
        item = list_item.get_item()
        box = list_item.get_child()
        icon = box.get_first_child()
        column = icon.get_next_sibling()
        hint = column.get_next_sibling()
        set_entry_icon(icon, item.entry)
        name = column.get_first_child()
        name.set_label(item.entry.name)
        name.get_next_sibling().set_label(item.entry.explanation)
        hint.set_label(item.hint)
        box.update_property([Gtk.AccessibleProperty.LABEL], [f"{item.entry.name}. {item.entry.explanation}"])


@dataclass
class _Context:
    """What the lists need besides the entries, read once per scan."""

    unit_states: dict[str, str]
    autostart_on: set[str]
    running: set[str]
    quiet: set[str]


def _read_context(inventory) -> _Context:
    unit_states = {unit.name: unit.active for unit in inventory.units}
    # The apps the Startup apps page gives a switch, those that are on (desktop_files.is_app): not the parts of the
    # system that Linux Mint's Startup Applications also lists, like the Bluetooth icon (owner 12/12).
    enabled = {item.file_name for item in inventory.autostart if item.enabled and desktop_files.is_app(item)}
    autostart_on = {e.id for e in inventory.entries if enabled.intersection(e.autostart)}
    running = {e.id for e in inventory.entries
               if e.ram_bytes is not None or any(rowmodel.unit_status(unit_states.get(u, ""))[1] == "success"
                                                 for u in e.units)}
    return _Context(unit_states, autostart_on, running, rowmodel.quiet_service_ids(inventory.entries,
                                                                                    inventory.units))


def _error_sentence() -> str:
    return _("Something went wrong while reading what is installed. Try again.")


class InstalledView(Adw.Bin):
    compact = GObject.Property(type=bool, default=False)

    def __init__(self, store, jobs, *, on_open_entry: Callable[[Entry], None],
                 on_action: Callable[[Entry, str], None],
                 on_search_site: Callable[[str], None] | None = None,
                 on_open_system_updates: Callable[[], None] | None = None) -> None:
        """store: the InventoryStore; jobs: the JobController (only `busy` is read; the window calls on_job_change
        when it changes); on_open_entry(entry) for a click on a row; on_action(entry, action) for a button;
        on_search_site(text) for the button of a search that found nothing here (Find apps looks for it);
        on_open_system_updates() for View on the System parts row of "Updates available" (the Updates page's)."""

        super().__init__()
        self.store = store
        self.jobs = jobs
        self._on_open = on_open_entry
        self._on_action = on_action
        self._on_search_site = on_search_site
        self._on_open_system_updates = on_open_system_updates
        self.filter_key = "all"
        self.sort_key = "name"
        self.query = ""
        self.show_stopped = False
        self.state = ""
        self._busy = False
        # The entry a job updates, reinstalls or removes, the action and its percent (on_job_change).
        self._running: tuple[str, str, int | None] | None = None
        self._home = str(Path.home())   # where this account may remove an AppImage (rowmodel.possible_actions)
        self._silent = False   # while search() sets the entry's text, whose own signal must not search again
        self._keep_scroll = False
        self._tab = Tab.YOURS
        self._context: tuple[object, _Context] | None = None
        self._dirty = {Tab.YOURS: True, Tab.SYSTEM: True}
        self._rows: dict[Tab, dict[str, list[EntryRow]]] = {Tab.YOURS: {}, Tab.SYSTEM: {}}
        self.stopped_button: Gtk.Button | None = None
        # The System tab's folds: the section of each expander as drawn now, and the ones the person opened (kept for
        # the session; a search opens the sections with matches without touching this).
        self.expanders: dict[str, Adw.ExpanderRow] = {}
        self._open: set[str] = set()
        self._folding = False   # while a drawing sets the folds, whose own signal must not be taken for a click
        # The toast of a scan that failed while a list was showing, and the error it spoke of.
        self.error_toast: Adw.Toast | None = None
        self._toasted = ""
        self._scrolls: dict[Tab, Gtk.ScrolledWindow] = {}

        self.tabs = {Tab.YOURS: Adw.Bin(), Tab.SYSTEM: Adw.Bin()}
        self.pages = Adw.ViewStack()
        self.pages.add_titled_with_icon(self.tabs[Tab.YOURS], Tab.YOURS.value, _("Your apps"), "view-app-grid-symbolic")
        self.pages.add_titled_with_icon(self.tabs[Tab.SYSTEM], Tab.SYSTEM.value, _("System"),
                                        "applications-system-symbolic")
        self.pages.connect("notify::visible-child-name", self._on_tab)

        # The sidebar chooses the tab (set_mode): no switcher, the page's name as the title.
        self.mode = "installed"
        self.title = Adw.WindowTitle(title=_mode_title(self.mode))
        self.header = Adw.HeaderBar(title_widget=self.title)
        self.refresh_button = Gtk.Button(icon_name="view-refresh-symbolic", tooltip_text=_("Refresh"))
        self.refresh_button.update_property([Gtk.AccessibleProperty.LABEL], [_("Refresh")])
        self.refresh_button.connect("clicked", lambda _button: self.refresh())
        self.header.pack_start(self.refresh_button)
        self._full_menu = self._build_menu()
        self._sort_menu = Gio.Menu()
        self._sort_menu.append_section(_("Sort by"), self._full_menu.get_item_link(1, Gio.MENU_LINK_SECTION))
        self.filter_button = Gtk.MenuButton(label=_("Filter"), always_show_arrow=True, menu_model=self._full_menu)
        self.header.pack_end(self.filter_button)
        self.search_toggle = Gtk.ToggleButton(icon_name="system-search-symbolic", tooltip_text=_("Search this computer"))
        self.search_toggle.update_property([Gtk.AccessibleProperty.LABEL], [_("Search this computer")])
        self.header.pack_end(self.search_toggle)

        self.entry = Gtk.SearchEntry(hexpand=True, placeholder_text=_("Search this computer, accents are optional"))
        self.entry.update_property([Gtk.AccessibleProperty.LABEL], [_("Search this computer")])
        self.entry.connect("search-changed", self._on_typed)
        # The word Lotus still holds in the box counts as typed, after the same wait as a change of the text.
        self.preedit = Preedit(self.entry, self._on_typed, wait=self.entry.get_search_delay())
        self.search_bar = Gtk.SearchBar(child=clamp(self.entry, 560), search_mode_enabled=False)
        self.search_bar.connect_entry(self.entry)
        self.search_toggle.bind_property("active", self.search_bar, "search-mode-enabled",
                                         GObject.BindingFlags.BIDIRECTIONAL)

        loading = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=16, valign=Gtk.Align.CENTER)
        loading.append(Gtk.Spinner(spinning=True, width_request=32, height_request=32))
        loading.append(label(_("Looking at what this computer has…"), "dim-label", xalign=0.5))
        self.problem = Adw.StatusPage(icon_name="dialog-warning-symbolic",
                                      title=_("The computer could not be looked at"),
                                      description=GLib.markup_escape_text(_error_sentence()))
        self.problem.set_child(_status_button(_("Try again"), self.refresh))
        self.states = Gtk.Stack()
        self.states.add_named(loading, "loading")
        self.states.add_named(self.problem, "error")
        self.states.add_named(self.pages, "lists")

        self.toasts = Adw.ToastOverlay(child=self.states)
        toolbar = Adw.ToolbarView(content=self.toasts)
        toolbar.add_top_bar(self.header)
        toolbar.add_top_bar(self.search_bar)
        self.root_page = Adw.NavigationPage(title=_("Installed"), tag="installed", child=toolbar)
        self.navigation = Adw.NavigationView()
        self.navigation.add(self.root_page)
        # The page's own width decides when the buttons fold (the sidebar takes a part of the window).
        breakpoints = Adw.BreakpointBin(width_request=360, height_request=200, child=self.navigation)
        narrow = Adw.Breakpoint.new(Adw.BreakpointCondition.parse(f"max-width: {COMPACT_WIDTH}sp"))
        narrow.add_setter(self, "compact", True)
        breakpoints.add_breakpoint(narrow)
        self.set_child(breakpoints)
        self.connect("notify::compact", self._on_compact)

        self._busy = bool(jobs.busy)
        store.subscribe(self._on_store)
        self._on_store()

    # What the person can change -------------------------------------------------------------

    def _build_menu(self) -> Gio.Menu:
        group = Gio.SimpleActionGroup()
        menu = Gio.Menu()
        for name, names, current, setter in (("filter", _filter_names(), self.filter_key, self.set_filter),
                                              ("sort", _sort_names(), self.sort_key, self.set_sort)):
            action = Gio.SimpleAction.new_stateful(name, GLib.VariantType.new("s"), GLib.Variant.new_string(current))
            action.connect("activate", lambda act, value, set_=setter: (act.set_state(value),
                                                                          set_(value.get_string())))
            group.add_action(action)
            section_menu = Gio.Menu()
            for key, text in names.items():
                item = Gio.MenuItem.new(text, None)
                item.set_action_and_target_value(f"installed.{name}", GLib.Variant.new_string(key))
                section_menu.append_item(item)
            menu.append_section(_("Show") if name == "filter" else _("Sort by"), section_menu)
        self.insert_action_group("installed", group)
        self._actions = group
        return menu

    def menu_labels(self) -> dict[str, list[str]]:
        menu = self.filter_button.get_menu_model()
        found = {}
        for index, name in enumerate(("filter", "sort")):
            section_menu = menu.get_item_link(index, Gio.MENU_LINK_SECTION)
            found[name] = [section_menu.get_item_attribute_value(i, "label").get_string()
                           for i in range(section_menu.get_n_items())]
        return found

    def set_filter(self, key: str) -> None:
        if key not in rowmodel.FILTERS:
            raise ValueError(f"no filter {key!r}")
        self.filter_key = key
        self._set_state_of("filter", key)
        self._redraw()

    def set_sort(self, key: str) -> None:
        if key not in rowmodel.SORTS:
            raise ValueError(f"no sort {key!r}")
        self.sort_key = key
        self._set_state_of("sort", key)
        self._redraw()

    def _set_state_of(self, name: str, key: str) -> None:
        action = self._actions.lookup_action(name)
        if action.get_state().get_string() != key:
            action.set_state(GLib.Variant.new_string(key))

    def search(self, text: str) -> None:
        self.query = text
        if self.entry.get_text() != text:
            self._silent = True
            self.entry.set_text(text)
            self._silent = False
        self._redraw()

    def _on_typed(self, *_args) -> None:
        """The box's text or the word held in it changed: the lists show what the box shows, and so does the button of
        a search that found nothing. The box is not written to: the word would be in it twice, as text and as the
        preedit."""

        if self._silent:
            return
        text = self.preedit.shown_text()
        if text != self.query:
            self.query = text
            self._redraw()

    def show_tab(self, tab: Tab) -> None:
        self.pages.set_visible_child_name(tab.value)

    def set_mode(self, mode: str) -> None:
        """The sidebar's Installed, System parts or Running now: the tab, the title and, for Running now, the filter
        (fixed: the menu only sorts) and the sort by memory."""

        if mode not in MODES:
            raise ValueError(f"no mode {mode!r}")
        if mode == self.mode and self.pages.get_visible_child_name() == MODES[mode][0].value:
            return
        before = self.mode
        self.mode = mode
        tab, fixed = MODES[mode]
        self.title.set_title(_mode_title(mode))
        self.root_page.set_title(_mode_title(mode))
        if self.navigation.get_visible_page() is not self.root_page:
            self.navigation.pop_to_page(self.root_page)
        self.filter_button.set_menu_model(self._sort_menu if fixed else self._full_menu)
        if fixed:
            self.filter_key = fixed
            self.sort_key = "ram"
        elif MODES[before][1]:
            self.filter_key, self.sort_key = "all", "name"
        self._set_state_of("filter", self.filter_key if self.filter_key in _filter_names() else "all")
        self._set_state_of("sort", self.sort_key)
        self.filter_button.set_label(_("Sort") if fixed else _("Filter"))
        self.show_tab(tab)
        self._redraw()

    def refresh(self) -> None:
        """Scan again, with the memory each entry uses (when the section opens and for Refresh, nothing else)."""

        self.store.load(ram=True)

    def on_job_change(self, running: tuple[str, str, int | None] | None = None) -> None:
        """The window tells the view that a job started, went on or ended: while one runs, no button works, and the
        row of the entry it updates, reinstalls or removes says how far it is instead ("Updating… 45%", spec 7.9).
        running: that entry's id, the action and the percent (None when unknown)."""

        busy = bool(self.jobs.busy)
        if busy == self._busy and running == self._running:
            return
        every_row = busy != self._busy
        changed = {item[0] for item in (self._running, running) if item is not None}
        self._busy, self._running = busy, running
        for rows in self._rows.values():
            for group in rows.values():
                for row in group:
                    if every_row or row.entry.id in changed:
                        row.set_buttons(*rowmodel.row_buttons(row.entry, busy=busy,
                                                              running=self._running_of(row.entry), home=self._home))

    def _running_of(self, entry: Entry) -> tuple[str, int | None] | None:
        running = self._running
        return (running[1], running[2]) if running is not None and running[0] == entry.id else None

    def section_rows(self, tab: Tab) -> dict[str, list[EntryRow]]:
        """The rows of a tab by section, as drawn now."""

        self._ensure(tab)
        return self._rows[tab]

    # Drawing -------------------------------------------------------------------------------

    def _on_store(self) -> None:
        inventory = self.store.inventory
        if inventory is None:
            # A retry keeps the old error in the store until it ends: while it runs, the spinner shows.
            self.state = "error" if self.store.error and not self.store.loading else "loading"
        else:
            self.state = "lists"
        self.states.set_visible_child_name(self.state)
        self.refresh_button.set_sensitive(not self.store.loading)
        self._announce_error()
        self._redraw(keep_scroll=True)

    def _announce_error(self) -> None:
        """A scan that failed while a list shows keeps the list and says so once, with a way to try again."""

        error = self.store.error
        if self.store.loading or not error:
            # While a scan runs the store keeps the old error; whatever the scan ends with is news again.
            self._toasted = ""
        elif self.store.inventory is not None and error != self._toasted:
            self._toasted = error
            self.error_toast = Adw.Toast(title=_error_sentence(), button_label=_("Try again"), timeout=0)
            self.error_toast.connect("button-clicked", lambda _toast: self.refresh())
            self.toasts.add_toast(self.error_toast)

    def _on_tab(self, *_args) -> None:
        self._tab = Tab(self.pages.get_visible_child_name())
        self._ensure(self._tab)

    def _on_compact(self, *_args) -> None:
        compact = self.compact
        for rows in self._rows.values():
            for group in rows.values():
                for row in group:
                    row.set_compact(compact)

    def _redraw(self, keep_scroll: bool = False) -> None:
        self._dirty = {Tab.YOURS: True, Tab.SYSTEM: True}
        self._keep_scroll = keep_scroll
        if self.store.inventory is not None:
            self._ensure(self._tab)

    def _ensure(self, tab: Tab) -> None:
        if self._dirty[tab] and self.store.inventory is not None:
            self._dirty[tab] = False
            self._draw(tab)

    def _context_now(self):
        inventory = self.store.inventory
        if self._context is None or self._context[0] is not inventory:
            self._context = (inventory, _read_context(inventory))
        return self._context[1]

    def _draw(self, tab: Tab) -> None:
        inventory = self.store.inventory
        context = self._context_now()
        asked = dict(tab=tab, filter_key=self.filter_key, query=self.query, autostart_on=context.autostart_on,
                     running=context.running)
        hidden = set() if self.show_stopped else context.quiet
        entries = rowmodel.sort_entries(rowmodel.filter_entries(inventory.entries, hidden=hidden, **asked),
                                        self.sort_key)
        stopped = 0
        if hidden and tab is Tab.SYSTEM:
            stopped = len(rowmodel.filter_entries(inventory.entries, hidden=set(), **asked)) - len(entries)
        by_section: dict[str, list[Entry]] = {}
        for entry in entries:
            by_section.setdefault(entry.section, []).append(entry)
        if self.mode == "running":   # one list, the most memory first, whatever kind each one is
            by_section = {"running": entries} if entries else {}
        rows: dict[str, list[EntryRow]] = {}
        self.stopped_button = None
        page = page_box()
        folds = boxed_list() if tab is Tab.SYSTEM else None
        if tab is Tab.SYSTEM:
            self.expanders = {}
        names = SECTIONS[tab]
        if self.mode == "running":
            names = ("running",)
        elif self.filter_key in rowmodel.BOTH_TABS:   # the other tab's programs too
            names = list(dict.fromkeys([*SECTIONS[tab], *(n for t in SECTIONS for n in SECTIONS[t])]))
        for name in names:
            found = by_section.get(name, [])
            if name == "libraries":
                if found:
                    folds.append(self._libraries_section(found))
            elif found or (name == "services" and stopped):
                rows[name] = [self._row(entry, context) for entry in found]
                if folds is not None:
                    folds.append(self._fold(name, rows[name], stopped if name == "services" else 0))
                else:
                    page.append(self._section(name, rows[name]))
        if folds is not None and folds.get_first_child() is not None:
            page.append(folds)
        system_updates = self._system_updates(tab)
        if system_updates is not None:
            page.append(system_updates)
        self._rows[tab] = rows
        if page.get_first_child() is None:
            body: Gtk.Widget = self._nothing_matches()
        else:
            body = self._scroller(tab, clamp(page))
        if self.tabs[tab].get_child() is not body:
            self.tabs[tab].set_child(body)

    def _system_updates(self, tab: Tab) -> Gtk.Widget | None:
        """Under "Updates available" of the apps: the System parts row of the Updates page, which the sidebar's count
        holds too (updates.updates_count), so the list and the count say the same (owner check 13/12)."""

        view = getattr(self.store, "updates", None)
        if self.filter_key != "updates" or tab is not Tab.YOURS or self.mode == "running" or view is None \
                or not view.system or self.query.strip():
            return None
        from .. import updates_text

        listbox = boxed_list()
        row = Gtk.ListBoxRow(activatable=False)
        row.add_css_class("app-row")
        box = Gtk.Box(spacing=12)
        icon = themed_image("package-x-generic", size=ICON_SIZE)
        icon.add_css_class("app-icon")
        box.append(icon)
        column = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2, valign=Gtk.Align.CENTER, hexpand=True)
        title, sentence = _("System parts"), updates_text.system_sentence(view)
        column.append(label(title, "row-title", lines=1))
        column.append(secondary(sentence, lines=2))
        box.append(column)
        if self._on_open_system_updates is not None:
            button = Gtk.Button(label=_("View"), valign=Gtk.Align.CENTER, tooltip_text=_("System parts"))
            button.add_css_class("tinted")
            button.connect("clicked", lambda _button: self._on_open_system_updates())
            box.append(button)
        row.set_child(box)
        row.update_property([Gtk.AccessibleProperty.LABEL], [f"{title}. {sentence}"])
        listbox.append(row)
        return listbox   # no title of its own: the row's name says it, as on the Updates page

    def _nothing_matches(self) -> Adw.StatusPage:
        page = Adw.StatusPage(icon_name="edit-find-symbolic", title=_("Nothing matches"),
                              description=GLib.markup_escape_text(_("Try other words, or choose another filter.")))
        text = self.query.strip()
        if text and self._on_search_site is not None:
            button = Gtk.Button(label=_("Search Find apps for “%s”") % text, halign=Gtk.Align.CENTER)
            button.add_css_class("tinted")
            button.connect("clicked", lambda _button: self._on_search_site(text))
            page.set_child(button)
        return page

    def _scroller(self, tab: Tab, content: Gtk.Widget) -> Gtk.ScrolledWindow:
        """The tab's scrolled window, kept from one drawing to the next so a new scan leaves the list where it was."""

        scroller = self._scrolls.get(tab)
        if scroller is None:
            scroller = self._scrolls[tab] = scrolled(content)
            return scroller
        adjustment = scroller.get_vadjustment()
        wanted = adjustment.get_value() if self._keep_scroll else 0.0
        scroller.set_child(content)
        if not wanted:
            adjustment.set_value(0)
        else:
            def restore(adj: Gtk.Adjustment, *_args) -> None:
                if adj.get_upper() - adj.get_page_size() >= wanted:
                    adj.set_value(wanted)
                    adj.disconnect(handler)

            handler = adjustment.connect("changed", restore)
            GLib.timeout_add_seconds(2, lambda: (adjustment.disconnect(handler) if
                                                 GObject.signal_handler_is_connected(adjustment, handler) else None,
                                                 False)[1])
        return scroller

    def _row(self, entry: Entry, context: _Context) -> EntryRow:
        buttons, status = rowmodel.row_buttons(entry, busy=self._busy, running=self._running_of(entry),
                                               home=self._home)
        if self.mode == "running" and self._running_of(entry) is None:
            # What runs and how much memory it takes; reinstalling or removing is Installed's (the row opens its page).
            buttons, status = [], ""
        # "Running." after each line of Running now says what the page says. A catalog app with several sources
        # says which one its copy is from (one row per app, owner 14/12).
        sentence = entry.explanation if self.mode == "running" else rowmodel.row_sentence(entry, context.unit_states)
        return EntryRow(entry, buttons, status, rowmodel.sort_hint(entry, self.sort_key),
                        sentence=with_entry_source(entry, sentence), on_action=self._on_action,
                        compact=self.compact)

    def _open_row(self, _listbox, row) -> None:
        if isinstance(row, EntryRow):
            self._on_open(row.entry)

    def _stopped_row(self) -> Gtk.ListBoxRow:
        self.stopped_button = Gtk.Button(label=_("Show stopped services too"), halign=Gtk.Align.CENTER,
                                         margin_top=6, margin_bottom=6)
        self.stopped_button.add_css_class("flat")
        self.stopped_button.connect("clicked", lambda _button: self._show_stopped())
        return Gtk.ListBoxRow(child=self.stopped_button, activatable=False)

    def _section(self, name: str, rows: list[EntryRow]) -> Gtk.Widget:
        listbox = boxed_list()
        for row in rows:
            listbox.append(row)
        listbox.connect("row-activated", self._open_row)
        return section(rowmodel.section_title(name), listbox, hint=self._count(name, rows))

    def _fold(self, name: str, rows: list[EntryRow], stopped: int) -> Adw.ExpanderRow:
        """One section of the System tab: a row that folds its entries, with how many there are."""

        fold = Adw.ExpanderRow(title=rowmodel.section_title(name), use_markup=False,
                               subtitle=ngettext("%d item", "%d items", len(rows)) % len(rows))
        for row in rows:
            fold.add_row(row)
        if stopped:
            fold.add_row(self._stopped_row())
        # The expander keeps its rows in a list of its own; a click on a row activates that list.
        inner = (rows[0] if rows else self.stopped_button.get_parent()).get_parent()
        inner.connect("row-activated", self._open_row)
        self._folding = True
        fold.set_expanded(name in self._open or bool(self.query.strip()))
        self._folding = False
        fold.connect("notify::expanded", self._on_folded, name)
        self.expanders[name] = fold
        return fold

    def _on_folded(self, fold: Adw.ExpanderRow, _pspec, name: str) -> None:
        if self._folding or self.query.strip():
            return
        (self._open.add if fold.get_expanded() else self._open.discard)(name)

    @staticmethod
    def _count(name: str, rows: list[EntryRow]) -> str:
        if name == "windows":
            return ngettext("%d app", "%d apps", len(rows)) % len(rows)
        return ""

    def _libraries_section(self, libraries: list[Entry]) -> Gtk.ListBoxRow:
        """The libraries' row in the System list: how many, how big, and View."""

        total = sum(entry.disk_bytes for entry in libraries)
        text = ngettext("%(count)s part, %(size)s", "%(count)s parts, %(size)s", len(libraries)) % {
            "count": texts.count_text(len(libraries)), "size": texts.size_text(total)}
        row = Adw.ActionRow(title=rowmodel.section_title("libraries"), subtitle=text, use_markup=False,
                            activatable=False)
        row.add_prefix(themed_image("package-x-generic", size=ICON_SIZE))
        view = Gtk.Button(label=_("View"), valign=Gtk.Align.CENTER)
        view.add_css_class("tinted")
        view.connect("clicked", lambda _button: self._open_libraries(libraries))
        row.add_suffix(view)
        return row

    def _open_libraries(self, libraries: list[Entry]) -> None:
        self.navigation.push(LibrariesPage(libraries, on_open_entry=self._on_open, sort_key=self.sort_key))

    def _show_stopped(self) -> None:
        self.show_stopped = True
        self._redraw(keep_scroll=True)
