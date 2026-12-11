"""App lists: save the apps of this computer to a file, or install the apps of a file saved on another computer. The
work is the window's (applist_actions.py, the win.export-list and win.import-list actions); this page only says what
each one does. Before 2026-12-11 the two were items of the sidebar's menu.
"""

from __future__ import annotations

from gi.repository import Adw, GLib, Gtk

from ..i18n import _
from .common import boxed_list, clamp, page_box, scrolled, section


def _row(title: str, about: str, verb: str, action: str, icon: str) -> Adw.ActionRow:
    row = Adw.ActionRow(title=GLib.markup_escape_text(title), subtitle=GLib.markup_escape_text(about),
                        subtitle_lines=3)
    row.add_prefix(Gtk.Image(icon_name=icon, pixel_size=24, valign=Gtk.Align.CENTER))
    button = Gtk.Button(label=verb, valign=Gtk.Align.CENTER, action_name=action)
    row.add_suffix(button)
    row.set_activatable_widget(button)
    return row


class ListsView(Gtk.Box):
    def __init__(self) -> None:
        super().__init__(orientation=Gtk.Orientation.VERTICAL)
        listbox = boxed_list()
        listbox.append(_row(_("Save the list of your apps"),
                            _("The apps you installed, in one small file. Open it on another CaramOS computer to "
                              "install them all at once."), _("Save…"), "win.export-list", "document-save-symbolic"))
        listbox.append(_row(_("Install from a list"),
                            _("Open a list saved on another computer, choose the apps, and install them at once."),
                            _("Open…"), "win.import-list", "document-open-symbolic"))
        page = page_box()
        page.append(section(_("Take your apps to another computer"), listbox,
                            description=_("Handy for a new computer, or for every computer of a school lab.")))
        view = Adw.ToolbarView(content=scrolled(clamp(page)))
        view.add_top_bar(Adw.HeaderBar())
        self.append(view)
