"""Application entry point.

    caramos-app-center              open the app picker (the store list is hidden for now)
    caramos-app-center --first-run  autostart: open the app picker once, only where first run applies
    caramos-app-center --store      developers: open the store list, which needs the VNLF app site API
                                    before it ships again
    caramos-app-center caramos-app://install/<Flathub app id>
                                    an install link of the VNLF app site (caramos-app-center-link.desktop hands it
                                    over): the app's page. A running App Center takes it, in its own window.
    caramos-app-center --windows-file <file>
                                    a Windows installer (.exe, .msi) that was double-clicked
                                    (caramos-app-center-windows.desktop): the apps that do its job on CaramOS. A
                                    running App Center takes it too.
"""

from __future__ import annotations

import argparse
import sys

from ..i18n import _

from .. import firstrun, renderer
from ..catalog import CatalogError, data_dir, load_catalog

APP_ID = "net.vietnamlinuxfamily.CaramOSAppCenter"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="caramos-app-center")
    # --wizard was the picker's flag while the store was the default; still accepted.
    parser.add_argument("--wizard", action="store_true", help=argparse.SUPPRESS)
    parser.add_argument("--first-run", action="store_true", help="autostart mode: picker once per user")
    parser.add_argument("--store", action="store_true", help=argparse.SUPPRESS)
    parser.add_argument("--windows-file", metavar="FILE", help="a Windows installer: the apps that do its job")
    parser.add_argument("link", nargs="?", help="an install link, caramos-app://install/<Flathub app id>")
    args = parser.parse_args(sys.argv[1:] if argv is None else argv)

    if args.first_run and not firstrun.should_run():
        return 0
    try:
        # The UI does not check that recipes exist; the helper does before running anything.
        catalog = load_catalog(data_dir() / "catalog.json", recipe_dir=None)
    except CatalogError as exc:
        print(exc, file=sys.stderr)
        return 1

    renderer.apply()  # cairo where OpenGL would run on the CPU
    import gi

    gi.require_version("Gtk", "4.0")
    gi.require_version("Adw", "1")
    from gi.repository import Adw, Gio, GLib

    from .common import load_css
    from .window import MainWindow

    # An absolute path: an App Center that is already running has another working directory. File managers give a
    # path (%f); a file:// URI works too.
    windows_file = Gio.File.new_for_commandline_arg(args.windows_file).get_path() if args.windows_file else None
    if args.windows_file and windows_file is None:
        print(f"not a local file: {args.windows_file}", file=sys.stderr)
        return 1

    GLib.set_prgname("caramos-app-center")
    GLib.set_application_name(_("CaramOS App Center"))
    application = Adw.Application(application_id=APP_ID)
    # The link to open when this process makes the window (the window checks it; an invalid one gets an error page).
    pending = {"link": args.link, "windows_file": windows_file}

    def activate(app) -> None:
        if app.get_active_window() is not None:
            app.get_active_window().present()
            return
        load_css()
        link, pending["link"] = pending["link"], None
        path, pending["windows_file"] = pending["windows_file"], None
        direct = link is None and path is None
        window = MainWindow(app, catalog, store=args.store and not args.first_run and direct,
                            first_run=args.first_run and direct, link=link, windows_file=path)
        window.present()

    def open_link(_action, parameter) -> None:
        window = application.get_active_window()
        if window is None:
            pending["link"] = parameter.get_string()
            application.activate()
        else:
            window.open_link(parameter.get_string())
            window.present()

    def open_windows_file(_action, parameter) -> None:
        window = application.get_active_window()
        if window is None:
            pending["windows_file"] = parameter.get_string()
            application.activate()
        else:
            window.open_windows_file(parameter.get_string())
            window.present()

    # Install links and Windows files reach the App Center that is already running through these actions
    # (GApplication forwards them over D-Bus), so they never open a second window.
    for name, callback in (("open-link", open_link), ("open-windows-file", open_windows_file)):
        action = Gio.SimpleAction.new(name, GLib.VariantType.new("s"))
        action.connect("activate", callback)
        application.add_action(action)
    application.connect("activate", activate)
    if args.link is not None or windows_file is not None:
        try:
            application.register(None)
        except GLib.Error as exc:
            print(exc.message, file=sys.stderr)
            return 1
        if application.get_is_remote():
            if args.link is not None:
                application.activate_action("open-link", GLib.Variant("s", args.link))
            else:
                application.activate_action("open-windows-file", GLib.Variant("s", windows_file))
            connection = application.get_dbus_connection()
            if connection is not None:
                connection.flush_sync(None)
            return 0
    return application.run([sys.argv[0]])
