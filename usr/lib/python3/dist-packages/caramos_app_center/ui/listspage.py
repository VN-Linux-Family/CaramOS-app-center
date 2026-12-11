"""Back up apps: save the apps of this computer to a file, or install the apps of a file saved here or on another
computer. The work is the window's (applist_actions.py, the win.export-list and win.import-list actions); this page
says what each one does and, plainly, what the file holds and what it does not (the owner asked for it on 11/12:
people must not think their documents are kept). Before 2026-12-11 the two were items of the sidebar's menu; until the
evening of 11/12 the page was "App lists".
"""

from __future__ import annotations

from gi.repository import Adw, GLib, Gtk

from ..i18n import _
from .common import boxed_list, clamp, page_box, scrolled, section


def _fact(title: str, about: str, kept: bool) -> Adw.ActionRow:
    """A line of "What the backup holds": a tick for what it keeps, a cross for what it does not."""

    row = Adw.ActionRow(title=GLib.markup_escape_text(title), subtitle=GLib.markup_escape_text(about),
                        subtitle_lines=3)
    mark = Gtk.Image(icon_name="object-select-symbolic" if kept else "window-close-symbolic", pixel_size=16,
                     valign=Gtk.Align.CENTER)
    mark.add_css_class("success" if kept else "dim-label")
    mark.update_property([Gtk.AccessibleProperty.LABEL], [_("Kept") if kept else _("Not kept")])
    row.add_prefix(mark)
    return row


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
        listbox.append(_row(_("Back up your apps"),
                            _("Saves the names of the apps you installed in one small file."), _("Save…"),
                            "win.export-list", "document-save-symbolic"))
        listbox.append(_row(_("Install from a backup"),
                            _("Open a backup made here or on another CaramOS computer, choose the apps, and install "
                              "them at once."), _("Open…"), "win.import-list", "document-open-symbolic"))
        page = page_box()
        page.append(section(_("Back up and install again"), listbox,
                            description=_("Handy after installing CaramOS again, for a new computer, or for every "
                                          "computer of a school lab.")))
        facts = boxed_list()
        facts.append(_fact(_("Apps you installed from the App Center"), _("Zalo, WPS Office, Google Chrome and the "
                                                                          "others you chose."), True))
        facts.append(_fact(_("Apps you installed from Flathub"), _("Installed again from Flathub."), True))
        facts.append(_fact(_("Apps you installed from the Ubuntu archive"), _("GParted and the others you added."),
                           True))
        facts.append(_fact(_("Your files and the apps' data"),
                           _("Documents, pictures, chats, settings and passwords are not in the backup. Copy your "
                             "home folder to a USB drive to keep them."), False))
        facts.append(_fact(_("Apps that come with CaramOS"),
                           _("Firefox, Files, Notes and the other apps every CaramOS computer has already."), False))
        page.append(section(_("What the backup holds"), facts,
                            description=_("Only the names of the apps: the file is a few kilobytes.")))
        view = Adw.ToolbarView(content=scrolled(clamp(page)))
        view.add_top_bar(Adw.HeaderBar())
        self.append(view)
