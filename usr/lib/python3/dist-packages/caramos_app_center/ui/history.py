"""History: what was installed, removed and updated on this computer in the last 90 days, day by day (the scan's
history.change_days). An app that is still here opens its page; one that was removed can be installed again.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import datetime

from gi.repository import Adw, GLib, Gtk

from .. import texts
from ..history import CHANGE_DAYS, Change, ChangeDay
from ..i18n import _, ngettext
from ..model import Entry
from .common import app_icon, boxed_list, clamp, page_box, paragraph, scrolled, secondary, section, themed_image

ICON_SIZE = 32
# The filter of the header bar: (key, its words); key "" shows everything.
FILTERS = (("", lambda: _("Everything")), ("install", lambda: _("Installed")), ("remove", lambda: _("Removed")),
           ("update", lambda: _("Updated")))


def change_sentence(change: Change) -> str:
    """What happened, and when: "Installed at 16:42"."""

    at = change.time.strftime("%H:%M")
    if change.kind == "install":
        return _("Installed at %s") % at
    if change.kind == "remove":
        return _("Removed at %s") % at
    if change.version:
        return _("Updated to %(version)s at %(time)s") % {"version": change.version, "time": at}
    return _("Updated at %s") % at


def system_sentence(count: int) -> str:
    return ngettext("%d part of the system updated", "%d parts of the system updated", count) % count


class HistoryView(Gtk.Box):
    """The page. store: the window's InventoryStore (its inventory carries the changes); catalog: the App Center's
    apps; installed(): the ids of the catalog apps on the computer now. on_open_entry(entry) opens an installed app's
    page, on_open_app(app) a catalog app's page, on_install_package(package, name) installs an app of the Ubuntu
    archive again."""

    def __init__(self, store, catalog, *, installed: Callable[[], set[str]],
                 on_open_entry: Callable[[Entry], None], on_open_app: Callable[[object], None],
                 on_install_package: Callable[[str, str], None]) -> None:
        super().__init__(orientation=Gtk.Orientation.VERTICAL)
        self.store, self.catalog, self.installed = store, catalog, installed
        self.on_open_entry, self.on_open_app, self.on_install_package = on_open_entry, on_open_app, on_install_package
        self.filter_key = ""

        self.filter = Gtk.DropDown.new_from_strings([words() for _key, words in FILTERS])
        self.filter.update_property([Gtk.AccessibleProperty.LABEL], [_("Show")])
        self.filter.connect("notify::selected", self._on_filter)
        header = Adw.HeaderBar()
        header.pack_end(self.filter)
        self.body = Adw.Bin(vexpand=True)
        view = Adw.ToolbarView(content=self.body)
        view.add_top_bar(header)
        self.append(view)
        self.refresh()

    def _on_filter(self, dropdown: Gtk.DropDown, _param) -> None:
        self.filter_key = FILTERS[dropdown.get_selected()][0]
        self.refresh()

    def refresh(self) -> None:
        inventory = self.store.inventory
        if inventory is None:
            spinner = Gtk.Spinner(spinning=True, width_request=32, height_request=32)
            loading = Adw.StatusPage(title=_("Reading the history…"), child=spinner)
            self.body.set_child(loading)
            return
        entries = {entry.id: entry for entry in inventory.entries}
        packages = {package for entry in inventory.entries for package in entry.packages}
        installed = self.installed()
        page = page_box()
        intro = paragraph(secondary(ngettext("What was installed, removed and updated on this computer in the last "
                                             "%d day.", "What was installed, removed and updated on this computer "
                                             "in the last %d days.", CHANGE_DAYS) % CHANGE_DAYS))
        page.append(intro)
        today = datetime.now().date()
        shown = 0
        # Install again only on an app's newest change: an app removed twice offers it once, at the top.
        self._seen: set[str] = set()
        for day in inventory.changes:
            listbox = self._day(day, entries, packages, installed)
            if listbox is None:
                continue
            shown += 1
            page.append(section(texts.day_text(day.day, today), listbox))
        if not shown:
            empty = boxed_list()
            empty.append(Adw.ActionRow(title=_("Nothing to show") if self.filter_key else
                                       _("Nothing was installed, removed or updated yet")))
            page.append(empty)
        self.body.set_child(scrolled(clamp(page)))

    def _day(self, day: ChangeDay, entries: dict[str, Entry], packages: set[str],
             installed: set[str]) -> Gtk.ListBox | None:
        newest = []
        for change in day.changes:   # every change counts, also those the filter hides
            newest.append(self._identity(change) not in self._seen)
            self._seen.add(self._identity(change))
        shown = [(change, first) for change, first in zip(day.changes, newest)
                 if not self.filter_key or change.kind == self.filter_key]
        system = day.system_count if self.filter_key in ("", "update") else 0
        if not shown and not system:
            return None
        listbox = boxed_list()
        for change, first in shown:
            listbox.append(self._row(change, entries, packages, installed, newest=first))
        if system:
            note = Adw.ActionRow(title=GLib.markup_escape_text(system_sentence(system)))
            note.add_prefix(themed_image("applications-system-symbolic", size=16))
            listbox.append(note)
        listbox.connect("row-activated", lambda _listbox, row: getattr(row, "on_open", None) and row.on_open())
        return listbox

    @staticmethod
    def _identity(change: Change) -> str:
        return change.catalog_id or change.entry_id or change.package or change.name

    def _row(self, change: Change, entries: dict[str, Entry], packages: set[str], installed: set[str], *,
             newest: bool = True) -> Adw.ActionRow:
        entry = entries.get(change.entry_id)
        app = self.catalog.apps.get(change.catalog_id) if change.catalog_id else None
        if entry is None and app is not None:
            entry = next((e for e in entries.values() if e.catalog_id == app.id), None)
        row = Adw.ActionRow(title=GLib.markup_escape_text(change.name),
                            subtitle=GLib.markup_escape_text(change_sentence(change)))
        if entry is not None:
            from .installed import entry_icon

            row.add_prefix(entry_icon(entry, ICON_SIZE))
        elif app is not None:
            row.add_prefix(app_icon(app, ICON_SIZE))
        else:
            row.add_prefix(themed_image(*([change.icon] if change.icon else []), "application-x-executable",
                                        size=ICON_SIZE))
        here = entry is not None or (app is not None and app.id in installed) or \
            (bool(change.package) and change.package in packages)
        if entry is not None:
            row.set_activatable(True)
            row.add_suffix(Gtk.Image(icon_name="go-next-symbolic"))
            row.on_open = lambda entry=entry: self.on_open_entry(entry)
        elif change.kind == "remove" and newest and not here and (app is not None or change.package):
            again = Gtk.Button(label=_("Install again"), valign=Gtk.Align.CENTER)
            again.update_property([Gtk.AccessibleProperty.LABEL], [_("Install %s again") % change.name])
            if app is not None:
                again.connect("clicked", lambda _button, app=app: self.on_open_app(app))
            else:
                again.connect("clicked", lambda _button, change=change:
                              self.on_install_package(change.package, change.name))
            row.add_suffix(again)
        return row
