"""The pages of "Install like this computer" (spec 7.10): the list a file brings and what installing it would do, the
pages that say why there is none, the page after the install, and the file dialogs of the export and the import.

The file is untrusted. Every name drawn here passed applist.parse_list, and is still shown as plain text. Nothing here
installs: the page hands the ticked items to its owner (ui/applist_actions.py) when the person presses the button."""

from __future__ import annotations

import os
from collections.abc import Callable, Mapping
from datetime import date, datetime

from gi.repository import Adw, Gio, GLib, Gtk

from ..i18n import _, ngettext

from .. import applist, applist_flow
from ..catalog import Catalog
from ..flathub import FlathubApp
from .common import app_icon, background, boxed_list, clamp, generic_icon, label, page_box, page_title, paragraph, scrolled, \
    secondary, section

ICON_SIZE = 40


def pill(text: str, on_clicked: Callable[[], None], *, suggested: bool = False) -> Gtk.Button:
    """A button of a status page."""

    button = Gtk.Button(label=text)
    button.add_css_class("pill")
    button.add_css_class("suggested-action" if suggested else "tinted")
    button.connect("clicked", lambda _button: on_clicked())
    return button


def _button(text: str, on_clicked: Callable[[], None], *, suggested: bool = False) -> Gtk.Button:
    button = Gtk.Button(label=text, valign=Gtk.Align.CENTER)
    button.add_css_class("suggested-action" if suggested else "tinted")
    button.connect("clicked", lambda _button: on_clicked())
    return button


def _page(content: Gtk.Widget) -> Adw.ToolbarView:
    view = Adw.ToolbarView()
    view.add_top_bar(Adw.HeaderBar(show_title=False))
    view.set_content(content)
    return view


def loading_page() -> Gtk.Widget:
    box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=16, valign=Gtk.Align.CENTER)
    box.append(Gtk.Spinner(spinning=True, width_request=32, height_request=32))
    box.append(label(_("Checking the backup…"), "dim-label", xalign=0.5))
    return _page(box)


def status_page(kind: str, *, on_back: Callable[[], None]) -> Gtk.Widget:
    """Why there is no list to show: a file that is not one, one that cannot be read, or a check that failed. Nothing
    else happens: the file is not looked at any further."""

    title, text = applist_flow.problem_text(kind)
    page = Adw.StatusPage(icon_name="dialog-warning-symbolic", title=title, description=GLib.markup_escape_text(text))
    page.set_child(Gtk.Box(halign=Gtk.Align.CENTER))
    page.get_child().append(pill(_("Back"), on_back, suggested=True))
    return _page(page)


def done_page(done: int, failed: int, *, failed_list: Gtk.Widget | None, on_close: Callable[[], None],
              on_retry: Callable[[], None] | None, on_help: Callable[[], None] | None, has_packages: bool = False) -> Gtk.Widget:
    """After the install: how many apps are installed and, when some are not, which, with Try again and (when
    Feedback & Help is here) Ask for help. has_packages: the list installed apt packages, some of which (services,
    commands) have no launcher, so the page does not send all of them to the Start menu."""

    content = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=24)
    buttons = Gtk.Box(spacing=12, halign=Gtk.Align.CENTER)
    if failed:
        title = ngettext("%d app was not installed", "%d apps were not installed", failed) % failed
        sentences = []
        if done:
            sentences.append(ngettext("%d other app is installed.", "%d other apps are installed.", done) % done)
        if on_help is not None:
            sentences.append(_("Try again now or later. If it still fails, press Ask for help to send VNLF what "
                               "the installer logged."))
        else:
            sentences.append(_("Try again now or later. If it still fails, send the details below from "
                               "Feedback & Help."))
        # The description is Pango markup: "&" in "Feedback & Help" would hide it.
        page = Adw.StatusPage(icon_name="dialog-warning-symbolic", title=title,
                              description=GLib.markup_escape_text(" ".join(sentences)))
        if failed_list is not None:
            content.append(clamp(failed_list, 480))
        if on_help is not None:
            buttons.append(pill(_("Ask for help"), on_help))
        if on_retry is not None:
            buttons.append(pill(_("Try again"), on_retry))
    else:
        page = Adw.StatusPage(icon_name="emblem-ok-symbolic",
                              title=ngettext("Installed %d app", "Installed %d apps", done) % done,
                              description=_("Apps with a window are in the Start menu.") if has_packages else
                              ngettext("You can find it in the Start menu.", "You can find them in the Start menu.",
                                       done))
    buttons.append(pill(_("Close"), on_close, suggested=True))
    content.append(buttons)
    page.set_child(content)
    return _page(page)


class ImportPage(Adw.Bin):
    """What a list would do here: what will be installed (ticked, one row each), what is already here and what cannot be
    installed, and why. The button counts the ticked apps; with none ticked it is dimmed, so no empty request exists.

    plan: applist.plan_import's answer. names: what to call the apps already here (applist_flow.present_names).
    on_install(plan) gets the plan of the ticked items; on_cancel() leaves the page. this_computer: the computer in use
    saved the backup. With nothing to install, the page says so in one line and has only Close."""

    def __init__(self, plan: applist.ImportPlan, app_list: applist.AppList, catalog: Catalog, *,
                 on_install: Callable[[applist.ImportPlan], None], on_cancel: Callable[[], None],
                 names: Mapping[str, str] | None = None, this_computer: bool = False) -> None:
        super().__init__()
        self.plan = plan
        self.catalog = catalog
        self.on_install = on_install
        # item key -> its tick, its name (Flathub's names come later) and its line under the name.
        self.checks: dict[str, Gtk.CheckButton] = {}
        self._titles: dict[str, Gtk.Label] = {}
        self._notes: dict[str, Gtk.Label] = {}
        self.sizes = applist_flow.item_sizes(plan, catalog, None, None)
        self.flathub_names: dict[str, str] = {}

        column = page_box()
        head = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        head.append(page_title(_("Install from a backup")))
        head.append(paragraph(label(applist_flow.intro_text(app_list, this_computer=this_computer), "paragraph")))
        column.append(head)
        names = names or {}
        keys = [applist_flow.item_key(kind, name) for kind, name in applist_flow.item_pairs(plan)]
        # Owner check 13/12: with everything here, one line says it; the list of what is here only repeated it.
        everything_here = not keys and not plan.impossible
        if everything_here:
            column.append(paragraph(label(_("Everything in this backup is already on this computer."), "paragraph")))
        self._hint: Gtk.Label | None = None
        if keys:
            column.append(self._install_section())
        if plan.present and not everything_here:
            # A few packages can belong to one app (nginx and nginx-common): it is listed once, by its name.
            present = {names.get(item) or item: item if item in catalog.apps else "" for item in reversed(plan.present)}
            column.append(section(_("Already on this computer"), self._plain_list(
                [(name, catalog_id, "") for name, catalog_id in reversed(present.items())]),
                hint=applist_flow.hint_text(len(present), None)))
        if plan.impossible:
            column.append(section(_("Cannot be installed"), self._plain_list(
                [(item, item if item in catalog.apps else "", applist_flow.reason_text(reason))
                 for item, reason in plan.impossible]),
                hint=applist_flow.hint_text(len(plan.impossible), None)))

        bar = Gtk.Box(spacing=12)
        bar.add_css_class("action-bar")
        bar.append(Gtk.Box(hexpand=True))
        self.install_button = Gtk.Button(valign=Gtk.Align.CENTER, visible=bool(keys))
        self.install_button.add_css_class("suggested-action")
        self.install_button.connect("clicked", lambda _button: self._install())
        if keys:
            bar.append(_button(_("Cancel"), on_cancel))
            bar.append(self.install_button)
        else:   # nothing to install: no "Install 0 apps", only Close
            bar.append(_button(_("Close"), on_cancel, suggested=True))
        view = Adw.ToolbarView(bottom_bar_style=Adw.ToolbarStyle.RAISED_BORDER)
        view.add_top_bar(Adw.HeaderBar(show_title=False))
        view.set_content(scrolled(clamp(column)))
        view.add_bottom_bar(clamp(bar))
        self.set_child(view)
        self._refresh()

    # Rows ------------------------------------------------------------------------------------

    def _row(self, title: str, note: str, catalog_id: str, check: Gtk.CheckButton | None = None) -> Gtk.ListBoxRow:
        row = Gtk.ListBoxRow(activatable=check is not None)
        row.add_css_class("app-row")
        box = Gtk.Box(spacing=12)
        if check is not None:
            box.append(check)
        box.append(app_icon(self.catalog.apps[catalog_id], ICON_SIZE) if catalog_id else generic_icon(ICON_SIZE))
        column = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2, valign=Gtk.Align.CENTER, hexpand=True)
        title_label = label(title, "row-title", lines=1)
        column.append(title_label)
        note_label = secondary(note, lines=2)
        note_label.set_visible(bool(note))
        column.append(note_label)
        box.append(column)
        row.set_child(box)
        row.title_label, row.note_label = title_label, note_label
        return row

    def _plain_list(self, items: list[tuple[str, str, str]]) -> Gtk.ListBox:
        """Rows without a tick: (name, catalog id for the icon, line under the name)."""

        listbox = boxed_list()
        for title, catalog_id, note in items:
            listbox.append(self._row(title, note, catalog_id))
        return listbox

    def _install_section(self) -> Gtk.Widget:
        listbox = boxed_list()
        rows: list[Gtk.ListBoxRow] = []
        for kind, name in applist_flow.item_pairs(self.plan):
            key = applist_flow.item_key(kind, name)
            app = self.catalog.apps.get(name) if kind == "catalog" else None
            title = app.name if app is not None else name
            check = Gtk.CheckButton(active=True, valign=Gtk.Align.CENTER)
            check.update_property([Gtk.AccessibleProperty.LABEL], [title])
            check.connect("toggled", lambda _check: self._refresh())
            row = self._row(title, app.summary_text() if app is not None else "", name if app is not None else "", check)
            self.checks[key] = check
            self._titles[key], self._notes[key] = row.title_label, row.note_label
            rows.append(row)
            listbox.append(row)
        listbox.connect("row-activated", lambda _list, row: self._toggle(rows[row.get_index()]))
        box = section(_("Will be installed"), listbox, hint=applist_flow.hint_text(len(rows), None))
        # The hint is the last child of the section's heading line; it counts and sizes what is ticked.
        self._hint = box.get_first_child().get_last_child()
        return box

    def _toggle(self, row: Gtk.ListBoxRow) -> None:
        check = row.get_child().get_first_child()
        check.set_active(not check.get_active())

    # What is ticked --------------------------------------------------------------------------

    def _ticked(self) -> list[str]:
        return [key for key, check in self.checks.items() if check.get_active()]

    def checked_plan(self) -> applist.ImportPlan:
        return applist_flow.checked_plan(self.plan, set(self._ticked()))

    def _refresh(self) -> None:
        ticked = self._ticked()
        if self._hint is not None:
            self._hint.set_label(applist_flow.hint_text(len(ticked), applist_flow.size_total(self.sizes, ticked)))
        self.install_button.set_label(applist_flow.button_text(len(ticked)))
        self.install_button.set_sensitive(bool(ticked))

    def _install(self) -> None:
        if self._ticked():   # never an empty request, whatever clicked
            self.on_install(self.checked_plan())

    def set_details(self, flathub: Mapping[str, FlathubApp | None], apt: Mapping[str, int] | None) -> None:
        """What arrived in the background: Flathub's answers (names, summaries, sizes; None for an app Flathub does not
        answer for) and what apt would download (None when it could not tell)."""

        for app_id, info in flathub.items():
            key = applist_flow.item_key("flathub", app_id)
            if info is None or key not in self._titles:
                continue
            self.flathub_names[app_id] = info.name or app_id
            self._titles[key].set_label(info.name or app_id)
            self._notes[key].set_label(info.summary)
            self._notes[key].set_visible(bool(info.summary))
        self.sizes = applist_flow.item_sizes(self.plan, self.catalog, applist_flow.flathub_sizes(flathub), apt)
        self._refresh()


# File dialogs ------------------------------------------------------------------------------------

def _app_list_filters() -> tuple[Gio.ListStore, Gtk.FileFilter]:
    file_filter = Gtk.FileFilter()
    file_filter.set_name(_("CaramOS app backups"))
    file_filter.add_pattern(f"*{applist.EXTENSION}")
    filters = Gio.ListStore.new(Gtk.FileFilter)
    filters.append(file_filter)
    return filters, file_filter


def ask_save_path(parent: Gtk.Window, name: str, on_path: Callable[[str], None]) -> None:
    """Ask where to save: on_path gets the chosen path ("" when it is not a local one); nothing when it is dismissed."""

    dialog = Gtk.FileDialog(title=_("Back up your apps"), initial_name=name)
    filters, default = _app_list_filters()
    dialog.set_filters(filters)
    dialog.set_default_filter(default)

    def chosen(_dialog, result) -> None:
        try:
            file = dialog.save_finish(result)
        except GLib.Error:
            return
        on_path(file.get_path() or "")

    dialog.save(parent, None, chosen)


def ask_open_path(parent: Gtk.Window, on_path: Callable[[str], None]) -> None:
    dialog = Gtk.FileDialog(title=_("Install from a backup"))
    filters, default = _app_list_filters()
    dialog.set_filters(filters)
    dialog.set_default_filter(default)

    def chosen(_dialog, result) -> None:
        try:
            file = dialog.open_finish(result)
        except GLib.Error:
            return
        path = file.get_path()
        if path:
            on_path(path)

    dialog.open(parent, None, chosen)


def export_dialog(parent, entries) -> None:
    """Back up your apps, Save…: ask where to save, then write the list of what this computer's person installed (JSON,
    indent 2) in a thread, with its .caramos-apps name and in one step (applist_flow.save_export). A toast says how
    many apps are in it, or that it could not be saved. parent is the main window."""

    def chosen(path: str) -> None:
        def work() -> int:
            text, count = applist_flow.export_document(entries, now=datetime.now().astimezone(), environ=os.environ)
            if not path:
                raise OSError("not a local file")
            applist_flow.save_export(path, text)
            return count

        def done(count, error: Exception | None) -> None:
            if error is not None:
                title = _("The backup could not be saved.")
            else:
                title = ngettext("Backed up %d app.", "Backed up %d apps.", count) % count
            parent.toasts.add_toast(Adw.Toast(title=title, timeout=6))

        background(work, done)

    # Translators: the start of the name of an app backup file, as a file name: lower case, no accents, no spaces.
    ask_save_path(parent, applist.file_name(date.today(), _("app-backup")), chosen)
