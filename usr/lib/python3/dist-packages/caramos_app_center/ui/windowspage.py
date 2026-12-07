"""The page a Windows file opens (double-clicking an .exe or .msi, caramos-app-center-windows.desktop): what the file
is, the apps that do the same job on CaramOS, and asking the community when nobody knows yet (windows_files.py).

An app the App Center suggests opens on its own card, and any other Flathub app on the page an install link opens
(linkpage.py); Back comes here again.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass

from gi.repository import Adw, Gtk

from ..i18n import _, ngettext

from ..catalog import App
from ..windows_files import Look, ReportAnswer, Suggestion
from .common import app_icon, boxed_list, clamp, label, page_box, page_title, paragraph, scrolled, secondary, section, \
    themed_image
from .detail import display_url

TYPING_HELP = "https://caramos.vietnamlinuxfamily.net/go-tieng-viet/"
ICON_SIZE = 40


@dataclass(frozen=True)
class Choice:
    """A suggestion as the page shows it. app: the catalog's app, or a Flathub app made from what Flathub says about
    it; launch_id: the desktop file that opens it, when it is on this computer and is not one of the catalog's."""

    suggestion: Suggestion
    app: App
    installed: bool
    launch_id: str = ""


@dataclass
class Asking:
    """The state of "Ask the community" on the page: sending, or the site's answer."""

    sending: bool = False
    answer: ReportAnswer | None = None
    use: str = ""


def _header(on_back: Callable[[], None] | None) -> Adw.HeaderBar:
    header = Adw.HeaderBar(show_title=False)
    if on_back is not None:
        back = Gtk.Button(icon_name="go-previous-symbolic", tooltip_text=_("Back"))
        back.update_property([Gtk.AccessibleProperty.LABEL], [_("Back")])
        back.connect("clicked", lambda _button: on_back())
        header.pack_start(back)
    return header


def _link_row(title: str, url: str, tooltip: str, on_open: Callable[[str], None]) -> Gtk.ListBox:
    """A one-row list that opens url in the web browser: its title above the address."""

    listbox = boxed_list()
    row = Gtk.ListBoxRow(activatable=True)
    row.add_css_class("text-row")
    box = Gtk.Box(spacing=12)
    column = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2, hexpand=True)
    column.append(label(title, "row-title"))
    column.append(secondary(display_url(url), lines=1))
    box.append(column)
    icon = themed_image("adw-external-link-symbolic", "external-link-symbolic")
    icon.set_valign(Gtk.Align.CENTER)
    box.append(icon)
    row.set_child(box)
    row.set_tooltip_text(tooltip)
    listbox.append(row)
    listbox.connect("row-activated", lambda _list, _row: on_open(url))
    return listbox


def intro(look: Look, choices: list[Choice]) -> str:
    """The sentence above the apps: the program's own Linux version first when it has one."""

    if choices[0].suggestion.same and look.software is not None:
        return _("This is the Windows installer of %(name)s, and CaramOS does not install it. %(name)s also comes for "
                 "Linux: install it from here.") % {"name": look.software.name}
    return ngettext("This is an installer for Windows, and CaramOS does not install it. This app does the same job "
                    "on CaramOS.",
                    "This is an installer for Windows, and CaramOS does not install it. These apps do the same job "
                    "on CaramOS.", len(choices))


def choice_line(choice: Choice) -> str:
    """The line under an app's name."""

    if choice.suggestion.same:
        return _("The same program, made for Linux.")
    return choice.app.summary_text() or _("Does the same job on Linux.")


def _choice_row(choice: Choice, on_launch: Callable[[str], None]) -> Gtk.ListBoxRow:
    row = Gtk.ListBoxRow(activatable=True)
    row.add_css_class("app-row")
    box = Gtk.Box(spacing=12)
    box.append(app_icon(choice.app, ICON_SIZE))
    column = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2, valign=Gtk.Align.CENTER, hexpand=True)
    column.append(label(choice.app.name, "row-title", lines=1))
    column.append(secondary(choice_line(choice), lines=2))
    box.append(column)
    if choice.installed:
        status = secondary(_("Installed"), wrap=False, xalign=1.0)
        status.set_valign(Gtk.Align.CENTER)
        box.append(status)
        if choice.launch_id:
            button = Gtk.Button(label=_("Open"), valign=Gtk.Align.CENTER)
            button.add_css_class("tinted")   # DESIGN.md: the other buttons light green, the main one forest green
            button.set_tooltip_text(_("Open %s") % choice.app.name)
            button.connect("clicked", lambda _button: on_launch(choice.launch_id))
            box.append(button)
    arrow = themed_image("go-next-symbolic")
    arrow.set_valign(Gtk.Align.CENTER)
    box.append(arrow)
    row.set_child(box)
    row.set_tooltip_text(_("See %s") % choice.app.name)
    return row


def _choices(choices: list[Choice], on_choice, on_launch) -> Gtk.ListBox:
    """The apps; activating a row (a click, or Enter) opens the app's page."""

    listbox = boxed_list()
    for choice in choices:
        listbox.append(_choice_row(choice, on_launch))
    listbox.connect("row-activated", lambda _list, row: on_choice(choices[row.get_index()]))
    return listbox


def _ask_section(look: Look, asking: Asking, on_ask: Callable[[str], None], on_open: Callable[[str], None]) -> Gtk.Box:
    if asking.answer is not None:
        if asking.answer.matched:
            title, tooltip = _("The community knows this program"), _("Open its page in the web browser")
            text = _("The VNLF app site has a page for it, with what to use on Linux.")
        else:
            title, tooltip = _("See the answers"), _("Open the request in the web browser")
            text = _("Sent. People suggest apps on the VNLF app site; this page shows their answers.")
        return section(_("Asked the community"), _link_row(title, asking.answer.url, tooltip, on_open),
                       description=text)

    if look.software is None:
        description = _("Nobody has told the community what to use instead of this program yet. Ask, and people "
                        "suggest apps on the VNLF app site.")
    else:
        description = _("The community has no app for Linux in place of this program yet. Ask, and people suggest "
                        "one on the VNLF app site.")
    listbox = boxed_list()
    entry = Adw.EntryRow(title=_("What is it for? (optional)"))
    entry.set_text(asking.use)
    entry.set_sensitive(not asking.sending)
    listbox.append(entry)
    box = section(_("Ask the community for help"), listbox, description=description)

    note = secondary(_("Sends the file name (%s), the names written inside the file and what you type above. Not the "
                       "file, and nothing about you or this computer.") % look.windows_file.file_name)
    note.set_margin_top(8)
    box.append(note)
    button = Gtk.Button(label=_("Sending…") if asking.sending else _("Send"), halign=Gtk.Align.START)
    button.add_css_class("suggested-action")
    button.set_sensitive(not asking.sending)
    button.set_margin_top(12)

    def ask(*_args) -> None:
        asking.use = entry.get_text()
        on_ask(asking.use)

    button.connect("clicked", ask)
    entry.connect("entry-activated", ask)
    box.append(button)
    return box


def _always_send(value: bool, on_toggled: Callable[[bool], None]) -> Gtk.Box:
    box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
    check = Gtk.CheckButton(label=_("Always send the names of the Windows installers I open"), active=value)
    check.connect("toggled", lambda button: on_toggled(button.get_active()))
    box.append(check)
    hint = secondary(_("So the community sees which programs people need on Linux. Only the file name and the names "
                       "written inside the file. Off unless you tick it."))
    hint.set_margin_start(28)
    box.append(hint)
    return box


def windows_page(look: Look, choices: list[Choice], *, always_send: bool, asking: Asking,
                 on_choice: Callable[[Choice], None], on_launch: Callable[[str], None], on_ask: Callable[[str], None],
                 on_always_send: Callable[[bool], None], on_open: Callable[[str], None],
                 on_back: Callable[[], None] | None) -> Gtk.Widget:
    windows_file = look.windows_file
    column = page_box()
    head = Gtk.Box(spacing=16)
    icon = themed_image("application-x-ms-dos-executable", "application-x-msdownload", "application-x-executable",
                        size=64)
    icon.set_valign(Gtk.Align.START)
    head.append(icon)
    texts = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4, valign=Gtk.Align.CENTER, hexpand=True)
    title = look.software.name if look.software is not None else windows_file.title
    texts.append(page_title(title))
    if title != windows_file.file_name:
        texts.append(secondary(windows_file.file_name, lines=1))
    head.append(texts)
    column.append(head)

    if not look.installer:
        column.append(paragraph(label(_("This file is part of a program for Windows. CaramOS does not open it."), "paragraph")))
    elif look.vietnamese_input:
        column.append(paragraph(label(_("This is an installer for Windows, and there is no need for it: CaramOS types "
                              "Vietnamese out of the box, with the Lotus input method, in Telex or VNI."), "paragraph")))
        column.append(_link_row(_("How to type Vietnamese on CaramOS"), TYPING_HELP,
                                _("Open the page in the web browser"), on_open))
    elif choices:
        column.append(paragraph(label(intro(look, choices), "paragraph")))
        column.append(section(_("Use on CaramOS"), _choices(choices, on_choice, on_launch)))
    else:
        column.append(paragraph(label(_("This is an installer for Windows, and CaramOS does not install it."), "paragraph")))

    if look.installer and not look.vietnamese_input and look.software is not None:
        column.append(_link_row(_("Vote, or suggest another app"), look.software.url,
                                _("Open the program's page on the VNLF app site"), on_open))
    if look.installer and not look.vietnamese_input and (not choices or asking.answer is not None):
        column.append(_ask_section(look, asking, on_ask, on_open))
    if look.installer:
        column.append(_always_send(always_send, on_always_send))

    view = Adw.ToolbarView()
    view.add_top_bar(_header(on_back))
    view.set_content(scrolled(clamp(column)))
    return view


def windows_loading_page() -> Gtk.Widget:
    box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=16, valign=Gtk.Align.CENTER)
    box.append(Gtk.Spinner(spinning=True, width_request=32, height_request=32))
    box.append(label(_("Looking for apps that do the same job…"), "dim-label", xalign=0.5))
    view = Adw.ToolbarView()
    view.add_top_bar(Adw.HeaderBar(show_title=False))
    view.set_content(box)
    return view
