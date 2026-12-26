"""What to know before installing an app with a warning (catalog.py InstallWarning): the digital signature tools that
CaramOS did not make and has not tried with a real token.

The dialog has three answers: Cancel, Learn more and Install. Only Install goes ahead; Learn more opens the page about
the app in the web browser and installs nothing. Learn more is the default, so Enter never installs, but for
ENTER_INSTALLS: everyday apps whose warning says how they are made, not that they can do harm. There Enter opened a page
of GitHub instead of installing what the person had asked for.
"""

from __future__ import annotations

from collections.abc import Callable

from gi.repository import Adw, Gtk

from ..i18n import _

from ..catalog import App
from .common import label, open_uri

CANCEL, LEARN_MORE, INSTALL = "cancel", "learn-more", "install"
ENTER_INSTALLS = frozenset({"zalo-full", "line"})


def goes_ahead(response: str) -> bool:
    """Whether an answer of the dialog installs the app: only Install does (closing it is Cancel)."""

    return response == INSTALL


def needs_asking(app: App, agreed: set[str]) -> bool:
    """Whether the App Center asks before installing app: it has a warning the user has not agreed to yet."""

    return app.warning is not None and app.id not in agreed


def warning_dialog(app: App) -> Adw.AlertDialog:
    warning = app.warning
    dialog = Adw.AlertDialog(heading=warning.heading_text(), body=warning.body_text())
    try:
        dialog.set_prefer_wide_layout(True)
    except AttributeError:   # libadwaita older than 1.6
        pass
    points = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
    for text in warning.points_list():
        row = Gtk.Box(spacing=8)
        bullet = label("•", xalign=0.0)
        bullet.set_valign(Gtk.Align.START)
        row.append(bullet)
        line = label(text)
        line.set_hexpand(True)
        row.append(line)
        points.append(row)
    dialog.set_extra_child(points)
    dialog.add_response(CANCEL, _("Cancel"))
    dialog.add_response(LEARN_MORE, _("Learn more"))
    dialog.add_response(INSTALL, _("Install"))
    default = INSTALL if app.id in ENTER_INSTALLS else LEARN_MORE
    dialog.set_response_appearance(default, Adw.ResponseAppearance.SUGGESTED)
    dialog.set_default_response(default)
    dialog.set_close_response(CANCEL)
    return dialog


def ask_before_install(parent: Gtk.Widget, app: App, on_answer: Callable[[bool], None]) -> None:
    """Show app's warning over parent; on_answer(True) once the user picks Install, on_answer(False) for Cancel, Learn
    more (which opens the app's page) or closing the dialog. An app without a warning goes ahead at once."""

    if app.warning is None:
        on_answer(True)
        return
    dialog = warning_dialog(app)

    def on_response(_dialog, response: str) -> None:
        if response == LEARN_MORE:
            open_uri(parent, app.warning.learn_more_url())
        on_answer(goes_ahead(response))

    dialog.connect("response", on_response)
    dialog.present(parent)
