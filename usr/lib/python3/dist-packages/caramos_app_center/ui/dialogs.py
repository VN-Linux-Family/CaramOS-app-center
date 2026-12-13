"""The dialogs of an installed entry: the removal question or its refusal (rowmodel.removal_dialog's words), a question
before something that leaves the computer less protected, and a service's logs.

Each function presents its dialog on parent's window and returns it.
"""

from __future__ import annotations

from collections.abc import Callable

from gi.repository import Adw, Gdk, Gtk

from ..i18n import _

from ..rowmodel import DialogText
from .common import boxed_list, label

LOGS_WIDTH, LOGS_HEIGHT = 760, 520


def details_list(text: str) -> Gtk.ListBox:
    """A collapsed "Details" row holding technical text in monospace (DESIGN.md: the one place for it)."""

    expander = Adw.ExpanderRow(title=_("Details"), use_markup=False)
    body = label(text, "monospace", "details-text")
    body.set_selectable(True)
    row = Gtk.ListBoxRow(activatable=False, child=body)
    row.add_css_class("text-row")
    expander.add_row(row)
    listbox = boxed_list()
    listbox.append(expander)
    return listbox


def _root(parent):
    get_root = getattr(parent, "get_root", None)
    return get_root() if get_root is not None else None


def asking_removal(parent) -> bool:
    """Whether parent's window asks about a removal already, until it is answered: a double click on Remove asked twice
    (round 2), one question over the other."""

    return getattr(_root(parent), "_removal_question", None) is not None


def asked_removal(parent, dialog: Adw.Dialog) -> None:
    """dialog is parent's window's removal question until it is answered or closed (asking_removal)."""

    root = _root(parent)
    if root is None:
        return

    def answered(*_args) -> None:
        if getattr(root, "_removal_question", None) is dialog:
            root._removal_question = None

    root._removal_question = dialog
    dialog.connect("response", answered)
    dialog.connect("closed", answered)


def confirm_removal(parent: Gtk.Widget, text: DialogText, on_yes: Callable[[], None]) -> Adw.AlertDialog | None:
    """The removal question, Cancel and a red Remove; a refusal has only OK. The package names are under Details. None,
    and nothing asked, while the window shows a dialog already."""

    if asking_removal(parent):
        return None
    dialog = Adw.AlertDialog(heading=text.heading, body="\n".join(text.body))
    if text.details:
        dialog.set_extra_child(details_list(text.details))
    if text.allowed:
        dialog.add_response("cancel", _("Cancel"))
        dialog.add_response("remove", _("Remove"))
        dialog.set_response_appearance("remove", Adw.ResponseAppearance.DESTRUCTIVE)
        dialog.set_default_response("cancel")
        dialog.set_close_response("cancel")
        dialog.connect("response", lambda _dialog, response: on_yes() if response == "remove" else None)
    else:
        dialog.add_response("ok", _("OK"))
        dialog.set_default_response("ok")
        dialog.set_close_response("ok")
    asked_removal(parent, dialog)
    dialog.present(parent)
    return dialog


def confirm(parent: Gtk.Widget, heading: str, body: str, response: str, response_label: str,
            on_answer: Callable[[bool], None]) -> Adw.AlertDialog:
    """Cancel, and response_label in red: on_answer(True) when that is chosen, on_answer(False) for Cancel or Esc;
    once."""

    dialog = Adw.AlertDialog(heading=heading, body=body)
    dialog.add_response("cancel", _("Cancel"))
    dialog.add_response(response, response_label)
    dialog.set_response_appearance(response, Adw.ResponseAppearance.DESTRUCTIVE)
    dialog.set_default_response("cancel")
    dialog.set_close_response("cancel")
    answered = []

    def chosen(_dialog, choice: str) -> None:
        if not answered:
            answered.append(choice)
            on_answer(choice == response)

    dialog.connect("response", chosen)
    dialog.present(parent)
    return dialog


def show_logs(parent: Gtk.Widget, title: str, lines: list[str], *, on_as_admin: Callable[[], None] | None,
              readable: bool = True) -> Adw.Dialog:
    """A service's last log lines in monospace, with Copy. on_as_admin: the account could not read them and the
    helper can (a system service): "View as administrator" closes this dialog and calls it."""

    dialog = Adw.Dialog(title=title, content_width=LOGS_WIDTH, content_height=LOGS_HEIGHT)
    dialog.text = "\n".join(lines)
    view = Adw.ToolbarView()
    view.add_top_bar(Adw.HeaderBar())
    if lines:
        text = Gtk.TextView(editable=False, cursor_visible=False, monospace=True, wrap_mode=Gtk.WrapMode.WORD_CHAR,
                            top_margin=12, bottom_margin=12, left_margin=12, right_margin=12)
        text.get_buffer().set_text(dialog.text)
        view.set_content(Gtk.ScrolledWindow(child=text, vexpand=True))
    elif readable:
        view.set_content(Adw.StatusPage(icon_name="text-x-generic-symbolic", title=_("There is nothing in the logs yet.")))
    else:
        view.set_content(Adw.StatusPage(icon_name="changes-prevent-symbolic",
                                        title=_("Your account cannot read these logs.")))
    # DESIGN.md: the buttons at the right, the main one outermost.
    buttons = Gtk.Box(spacing=12, halign=Gtk.Align.END)
    buttons.add_css_class("action-bar")
    if lines:
        copy = Gtk.Button(label=_("Copy"))
        copy.add_css_class("tinted")
        copy.connect("clicked", lambda button: button.get_clipboard().set_content(
            Gdk.ContentProvider.new_for_value(dialog.text)))
        buttons.append(copy)
    if on_as_admin is not None:
        admin = Gtk.Button(label=_("View as administrator"))
        admin.add_css_class("suggested-action")
        admin.connect("clicked", lambda _button: (dialog.close(), on_as_admin()))
        buttons.append(admin)
    if buttons.get_first_child() is not None:
        view.add_bottom_bar(buttons)
    dialog.set_child(view)
    dialog.present(parent)
    return dialog
