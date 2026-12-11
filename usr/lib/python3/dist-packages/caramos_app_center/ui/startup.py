"""Startup apps: the programs that start when this account logs in, as Linux Mint's Startup Applications lists them
(autostart files without NoDisplay, shown in this session), each with a switch; apps can be added, and the ones this
account added can be taken away. The page reads the autostart folders itself: it does not wait for the scan of the
computer (inventory_store.py), and it reads them again whenever it opens or something changes.
"""

from __future__ import annotations

import os
from collections.abc import Callable
from pathlib import Path

from gi.repository import Adw, Gio, GLib, Gtk

from ..i18n import _

from .. import desktop_files, i18n, rowmodel, texts, useractions
from ..desktop_files import AutostartItem, Launcher
from ..protected import load_protected
from .common import Preedit, boxed_list, clamp, page_box, scrolled, secondary, section

ICON_SIZE = 32
SYSTEM_AUTOSTART = Path("/etc/xdg/autostart")


def _icon(name: str, size: int = ICON_SIZE) -> Gtk.Image:
    image = Gtk.Image(valign=Gtk.Align.CENTER, pixel_size=size)
    image.add_css_class("app-icon")
    if name.startswith("/") and Path(name).is_file():
        image.set_from_file(name)
    else:
        names = [name] if name and not name.startswith("/") else []
        image.set_from_gicon(Gio.ThemedIcon.new_from_names([*names, "application-x-executable"]))
    return image


def startup_items(home: Path, environ=os.environ, system_dir: Path = SYSTEM_AUTOSTART) -> list[AutostartItem]:
    """What Startup Applications lists for this account, by name."""

    names = desktop_files.desktop_names(environ)
    config = Path(environ.get("XDG_CONFIG_HOME") or home / ".config")
    items = desktop_files.scan_autostart(system_dir, config / "autostart", names, i18n.ui_language(environ))
    shown = [item for item in items if not item.no_display]
    return sorted(shown, key=lambda item: texts.fold(item.name))


class StartupView(Gtk.Box):
    """The page. home: whose autostart folder it changes; on_toast(text) says what happened."""

    def __init__(self, *, home: Path | None = None, on_toast: Callable[[str], None] | None = None,
                 entry_of: Callable[[str], object] | None = None) -> None:
        """entry_of(file name): the entry of Installed that the autostart file belongs to, once the scan of the
        computer is done (None before, or for none): its name and icon are the ones Installed shows."""

        super().__init__(orientation=Gtk.Orientation.VERTICAL)
        self.home = home or Path.home()
        self._entry_of = entry_of or (lambda _name: None)
        self._on_toast = on_toast or (lambda _text: None)
        self.locks = load_protected()
        self.items: list[AutostartItem] = []
        self.rows: dict[str, Adw.ActionRow] = {}

        add = Gtk.Button(icon_name="list-add-symbolic", tooltip_text=_("Add an app"))
        add.update_property([Gtk.AccessibleProperty.LABEL], [_("Add an app")])
        add.connect("clicked", lambda _button: self.ask_app())
        header = Adw.HeaderBar()
        header.pack_start(add)
        self.body = Adw.Bin(vexpand=True)
        view = Adw.ToolbarView(content=self.body)
        view.add_top_bar(header)
        self.append(view)
        self.refresh()

    def refresh(self) -> None:
        self.items = startup_items(self.home)
        page = page_box()
        listbox = boxed_list()
        self.rows = {}
        for item in sorted(self.items, key=lambda item: texts.fold(self._name(item))):
            row = self._row(item)
            self.rows[item.file_name] = row
            listbox.append(row)
        if not self.items:
            listbox.append(Adw.ActionRow(title=_("Nothing starts at login")))
        page.append(section(_("Start when you log in"), listbox, hint=self._count_text(),
                            description=_("Switch off what you do not need right after logging in: the computer is "
                                          "ready sooner. Apps whose own settings start them are not listed here.")))
        self.body.set_child(scrolled(clamp(page)))

    def _count_text(self) -> str:
        on = sum(1 for item in self.items if item.enabled)
        return _("%(on)d of %(all)d on") % {"on": on, "all": len(self.items)}

    def _name(self, item: AutostartItem) -> str:
        """An app added by the person keeps its own name; a program of the system reads as Installed names it."""

        entry = self._entry_of(item.file_name)
        return item.name if entry is None or desktop_files.removable(item) else entry.name

    def _row(self, item: AutostartItem) -> Adw.ActionRow:
        entry = self._entry_of(item.file_name)
        name = self._name(item)
        about = entry.explanation if entry is not None and entry.explanation else item.comment
        row = Adw.ActionRow(title=GLib.markup_escape_text(name), subtitle=GLib.markup_escape_text(about),
                            subtitle_lines=2)
        if entry is not None:
            from .installed import entry_icon

            row.add_prefix(entry_icon(entry, ICON_SIZE))
        else:
            row.add_prefix(_icon(item.icon))
        lock = self.locks.autostart_lock(item.file_name)
        if desktop_files.removable(item):
            remove = Gtk.Button(icon_name="user-trash-symbolic", valign=Gtk.Align.CENTER,
                                tooltip_text=_("Take it off this list"))
            remove.update_property([Gtk.AccessibleProperty.LABEL], [_("Take %s off this list") % item.name])
            remove.add_css_class("flat")
            remove.connect("clicked", lambda _button, item=item: self.ask_remove(item))
            row.add_suffix(remove)
        switch = Gtk.Switch(active=item.enabled, valign=Gtk.Align.CENTER)
        switch.update_property([Gtk.AccessibleProperty.LABEL], [_("Start %s at login") % item.name])
        if lock is not None and item.enabled:
            # Needed by the desktop: it stays on, and the row says why (Installed says the same).
            switch.set_sensitive(False)
            row.set_subtitle(GLib.markup_escape_text(rowmodel.lock_sentence(lock.reason)))
        switch.connect("notify::active", lambda sw, _p, item=item: self.toggle(item, sw.get_active()))
        row.add_suffix(switch)
        row.set_activatable_widget(switch)
        return row

    # What the person changes ---------------------------------------------------------------

    def toggle(self, item: AutostartItem, enabled: bool) -> None:
        if enabled == item.enabled:
            return
        try:
            useractions.toggle_autostart(item, enabled, self.home)
        except OSError:
            self._on_toast(_("%s could not be changed.") % item.name)
        self.refresh()

    def ask_remove(self, item: AutostartItem) -> None:
        dialog = Adw.AlertDialog(heading=_("Take %s off the list?") % item.name,
                                 body=_("It no longer starts when you log in. The app itself stays on the computer."))
        dialog.add_response("cancel", _("Cancel"))
        dialog.add_response("remove", _("Take off"))
        dialog.set_response_appearance("remove", Adw.ResponseAppearance.DESTRUCTIVE)
        dialog.set_default_response("cancel")
        dialog.set_close_response("cancel")
        dialog.connect("response", lambda _d, answer: answer == "remove" and self.remove(item))
        dialog.present(self)

    def remove(self, item: AutostartItem) -> None:
        try:
            useractions.remove_autostart(item, self.home)
        except (OSError, ValueError):
            self._on_toast(_("%s could not be changed.") % item.name)
        self.refresh()

    def ask_app(self) -> None:
        dialog = AppChooser(on_chosen=self.add_app, starting={item.file_name for item in self.items if item.enabled})
        dialog.present(self)

    def add_app(self, launcher: Launcher) -> None:
        try:
            useractions.add_autostart(launcher, self.home)
        except OSError:
            self._on_toast(_("%s could not be changed.") % launcher.name)
            return
        self.refresh()
        self._on_toast(_("%s will start when you log in.") % launcher.name)


def launchers(home: Path | None = None, environ=os.environ) -> list[Launcher]:
    """The apps of the menu, by name."""

    home = home or Path.home()
    found = desktop_files.scan_launchers(desktop_files.application_dirs(home, environ),
                                         desktop_files.desktop_names(environ), i18n.ui_language(environ))
    # Not the panels of the system settings (Sound, Night light…): nobody starts those at login.
    apps = (launcher for launcher in found if launcher.visible and "Settings" not in launcher.categories
            and not any(c.startswith("X-Cinnamon-Settings") for c in launcher.categories))
    return sorted(apps, key=lambda launcher: texts.fold(launcher.name))


class AppChooser(Adw.Dialog):
    """The apps of the menu with a search box; a click adds one."""

    def __init__(self, *, on_chosen: Callable[[Launcher], None], starting: set[str]) -> None:
        super().__init__(title=_("Add an app"), content_width=460, content_height=560)
        self.on_chosen = on_chosen
        self.apps = [launcher for launcher in launchers() if launcher.desktop_id not in starting]
        self.entry = Gtk.SearchEntry(placeholder_text=_("Search apps, accents are optional"), hexpand=True)
        self.entry.update_property([Gtk.AccessibleProperty.LABEL], [_("Search apps")])
        self.entry.connect("search-changed", lambda *_args: self._filter())
        self.preedit = Preedit(self.entry, lambda *_args: self._filter(), wait=self.entry.get_search_delay())
        self.listbox = boxed_list()
        self.listbox.set_selection_mode(Gtk.SelectionMode.NONE)
        self.rows: list[tuple[Adw.ActionRow, Launcher]] = []
        for launcher in self.apps:
            row = Adw.ActionRow(title=GLib.markup_escape_text(launcher.name),
                                subtitle=GLib.markup_escape_text(launcher.comment), activatable=True,
                                subtitle_lines=1)
            row.add_prefix(_icon(launcher.icon))
            row.connect("activated", lambda _row, launcher=launcher: self._choose(launcher))
            self.rows.append((row, launcher))
            self.listbox.append(row)
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12, margin_top=12, margin_bottom=18,
                      margin_start=18, margin_end=18)
        box.append(self.entry)
        box.append(self.listbox)
        view = Adw.ToolbarView(content=scrolled(box))
        view.add_top_bar(Adw.HeaderBar())
        self.set_child(view)
        self.set_focus(self.entry)

    def _filter(self) -> None:
        needle = texts.fold(self.preedit.shown_text()).strip()
        for row, launcher in self.rows:
            row.set_visible(not needle or needle in texts.fold(f"{launcher.name} {launcher.comment}"))

    def _choose(self, launcher: Launcher) -> None:
        self.close()
        self.on_chosen(launcher)
