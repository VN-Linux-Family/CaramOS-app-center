"""A small window with a few buttons, in the App Center's look, for the programs that the menu entries of its recipes run
(caramos-tailscale). It answers one question and is gone."""

from __future__ import annotations

import os
from collections.abc import Sequence
from pathlib import Path

from .. import gl_off, renderer


def ask(*, name: str, icon: str, title: str, heading: str, body: str, answers: Sequence[tuple[str, str]]) -> str:
    """The key of the answer clicked (answers: key and words), "" when the window was closed or Esc pressed. name: the
    desktop file without .desktop, by which the taskbar knows the window. A second start brings the first one's window to
    the front and answers "". The first answer has the cursor."""

    renderer.apply()
    with gl_off.while_gtk_opens(os.environ):
        import gi

        gi.require_version("Gtk", "4.0")
        gi.require_version("Adw", "1")
        from gi.repository import Adw, Gdk, GLib, Gtk

    if Gdk.Display.get_default() is None:
        raise RuntimeError("there is no screen for a window")

    from .common import label, load_css

    GLib.set_prgname(name)
    application = Adw.Application(application_id=f"net.vietnamlinuxfamily.{name.replace('-', '_')}")
    chosen = [""]

    def activate(app: Adw.Application) -> None:
        if app.get_active_window() is not None:
            app.get_active_window().present()
            return
        load_css()
        Gtk.IconTheme.get_for_display(Gdk.Display.get_default()).add_search_path(str(Path(icon).parent))
        window = Adw.ApplicationWindow(application=app, title=title, default_width=380, resizable=False,
                                       icon_name=Path(icon).stem)
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8, margin_start=24, margin_end=24, margin_bottom=24)
        picture = Gtk.Image.new_from_file(icon)
        picture.set_pixel_size(64)
        box.append(picture)
        for words, style in ((heading, "title-2"), (body, "dim-label")):
            line = label(words, style)
            line.set_halign(Gtk.Align.CENTER)
            line.set_justify(Gtk.Justification.CENTER)
            line.set_wrap(True)
            box.append(line)
        buttons = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8, margin_top=12)

        def answer(_button: Gtk.Button, key: str) -> None:
            chosen[0] = key
            window.close()

        for n, (key, words) in enumerate(answers):
            button = Gtk.Button(label=words)
            if n == 0:
                button.add_css_class("suggested-action")
                window.set_default_widget(button)
            button.connect("clicked", answer, key)
            buttons.append(button)
        box.append(buttons)
        view = Adw.ToolbarView(content=box)
        view.add_top_bar(Adw.HeaderBar(show_title=False))
        window.set_content(view)
        keys = Gtk.EventControllerKey()
        keys.connect("key-pressed", lambda _keys, key, *_rest: key == Gdk.KEY_Escape and (window.close() or True))
        window.add_controller(keys)
        window.present()
        buttons.get_first_child().grab_focus()

    application.connect("activate", activate)
    application.run([name])
    return chosen[0]
