"""Application entry point.

    caramos-app-center              open the window on Suggestions, the app picker
    caramos-app-center --page installed
                                    open it on a section: suggest, search, installed or updates (the launcher's
                                    right-click items). A running App Center shows the section in its own window.
    caramos-app-center --first-run  autostart: open the app picker once, only where first run applies
    caramos-app-center --store      what developers used for the old store list: now --page search
    caramos-app-center caramos-app://install/<Flathub app id>
                                    an install link of the VNLF app site (caramos-app-center-link.desktop hands it
                                    over): the app's page. A running App Center takes it, in its own window.
    caramos-app-center --windows-file <file>
                                    a Windows installer (.exe, .msi) that was double-clicked
                                    (caramos-app-center-windows.desktop): the apps that do its job on CaramOS. A
                                    running App Center takes it too.
    caramos-app-center --package-file <file>
                                    a .deb or an AppImage that was double-clicked (caramos-app-center-file.desktop):
                                    what it is and what installing it would do, with the App Center's own version of
                                    the app first when it has one. A running App Center takes it too.
    caramos-app-center --app-list <file>
                                    an app list (.caramos-apps) that was double-clicked
                                    (caramos-app-center-app-list.desktop): what it would install here. A running App
                                    Center takes it too.
"""

from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

from ..i18n import _

from .. import app_requests, desktop_files, desktop_launcher, firstrun, gl_off, malloc_tuning, renderer, session_env
from ..catalog import CatalogError, data_dir, load_catalog

APP_ID = "net.vietnamlinuxfamily.CaramOSAppCenter"
# The window's sections (window.SECTIONS), here too: the arguments are read before GTK is loaded.
PAGES = ("suggest", "search", "requests", "help", "installed", "updates", "history", "startup", "running", "system", "cleanup", "lists")


WINDOW_ICON = "caramos-app-center"

def parse_args(argv: list[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(prog="caramos-app-center")
    # --wizard was the picker's flag while the store was the default; still accepted.
    parser.add_argument("--wizard", action="store_true", help=argparse.SUPPRESS)
    parser.add_argument("--first-run", action="store_true", help="autostart mode: picker once per user")
    parser.add_argument("--page", choices=PAGES, help="the section to open")
    parser.add_argument("--store", action="store_true", help=argparse.SUPPRESS)
    parser.add_argument("--windows-file", metavar="FILE", help="a Windows installer: the apps that do its job")
    parser.add_argument("--app-list", metavar="FILE", help="an app list: what it would install on this computer")
    parser.add_argument("--package-file", metavar="FILE", help="a .deb or an AppImage: its page, to install it")
    parser.add_argument("link", nargs="?", help="an install link, caramos-app://install/<Flathub app id>")
    args = parser.parse_args(argv)
    if args.store and args.page is None:
        args.page = "search"
    return args


def _repair_autostart(system_dir: Path | None = None) -> None:
    config = Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config")
    system = [system_dir] if system_dir is not None else desktop_files.autostart_dirs(os.environ)
    try:
        desktop_files.repair_overrides(config / "autostart", system, desktop_files.desktop_names(os.environ))
    except OSError:
        pass


def main(argv: list[str] | None = None) -> int:
    args = parse_args(sys.argv[1:] if argv is None else argv)
    malloc_tuning.tune()   # before any thread: freed memory goes back to the system

    if args.first_run:
        desktop_launcher.refresh()  # every login: the Desktop copy of the launcher gets the App Center's icon
        _repair_autostart()  # every login: what App Center 1.0 to 1.3 switched off in Cinnamon is back in Mint's list
        app_requests.start_login_check()  # answers to "Ask for an app": a notification, in a process of its own
    if args.first_run and not firstrun.should_run():
        return 0
    if args.first_run:
        firstrun.wait_for_look_chooser()  # one window at a time: CaramOS's look chooser comes first
        if not firstrun.should_run():  # its close button ended the first login's windows, this picker too
            return 0
    try:
        # The UI does not check that recipes exist; the helper does before running anything.
        catalog = load_catalog(data_dir() / "catalog.json", recipe_dir=None)
    except CatalogError as exc:
        print(exc, file=sys.stderr)
        return 1

    session_env.remember()  # the apps the App Center opens get the session's values back (session_env.py)
    renderer.apply()  # cairo without a graphics card driver or with 8 GB of memory or less
    with gl_off.while_gtk_opens(os.environ):   # and then no OpenGL in memory either
        import gi

        gi.require_version("Gtk", "4.0")
        gi.require_version("Adw", "1")
        from gi.repository import Adw, Gio, GLib, Gtk

    from .common import load_css
    from .window import MainWindow

    # An absolute path: an App Center that is already running has another working directory. File managers give a
    # path (%f); a file:// URI works too.
    windows_file = Gio.File.new_for_commandline_arg(args.windows_file).get_path() if args.windows_file else None
    if args.windows_file and windows_file is None:
        print(f"not a local file: {args.windows_file}", file=sys.stderr)
        return 1
    app_list = Gio.File.new_for_commandline_arg(args.app_list).get_path() if args.app_list else None
    if args.app_list and app_list is None:
        print(f"not a local file: {args.app_list}", file=sys.stderr)
        return 1
    # The real path: the helper opens the file without following a link (local_install.take_copy).
    package_file = Gio.File.new_for_commandline_arg(args.package_file).get_path() if args.package_file else None
    if args.package_file and package_file is None:
        print(f"not a local file: {args.package_file}", file=sys.stderr)
        return 1
    package_file = os.path.realpath(package_file) if package_file else None

    GLib.set_prgname("caramos-app-center")
    GLib.set_application_name(_("CaramOS App Center"))
    # The window's icon, as caramos-app-center.desktop's. Xfce's window list (the Bar's "Hiện tên cửa sổ" of Tùy
    # biến) reads the window's own icon, which GTK 4 sets only from an icon name: it showed a blank one.
    Gtk.Window.set_default_icon_name(WINDOW_ICON)
    application = Adw.Application(application_id=APP_ID)
    # The link to open when this process makes the window (the window checks it; an invalid one gets an error page),
    # and the section to open on.
    pending = {"link": args.link, "windows_file": windows_file, "app_list": app_list, "package_file": package_file,
               "page": args.page}

    def activate(app) -> None:
        if app.get_active_window() is not None:
            app.get_active_window().present()
            return
        load_css()
        link, pending["link"] = pending["link"], None
        path, pending["windows_file"] = pending["windows_file"], None
        listing, pending["app_list"] = pending["app_list"], None
        package, pending["package_file"] = pending["package_file"], None
        page, pending["page"] = pending["page"], None
        direct = link is None and path is None and listing is None and package is None
        window = MainWindow(app, catalog, page=page or ("search" if package else "suggest"),
                            first_run=args.first_run and direct, link=link, windows_file=path, app_list=listing,
                            package_file=package)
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

    def open_app_list(_action, parameter) -> None:
        window = application.get_active_window()
        if window is None:
            pending["app_list"] = parameter.get_string()
            application.activate()
        else:
            window.open_app_list(parameter.get_string())
            window.present()

    def open_package_file(_action, parameter) -> None:
        window = application.get_active_window()
        if window is None:
            pending["package_file"] = parameter.get_string()
            application.activate()
        else:
            window.open_package_file(parameter.get_string())
            window.present()

    def show_page(_action, parameter) -> None:
        page = parameter.get_string()
        if page not in PAGES:   # the action comes over D-Bus: not only from this program's own arguments
            return
        window = application.get_active_window()
        if window is None:
            pending["page"] = page
            application.activate()
        else:
            window.show_section(page)
            window.present()

    # Install links, Windows files, app lists and sections reach the App Center that is already running through these actions
    # (GApplication forwards them over D-Bus), so they never open a second window.
    for name, callback in (("open-link", open_link), ("open-windows-file", open_windows_file),
                           ("open-app-list", open_app_list), ("open-package-file", open_package_file),
                           ("show-page", show_page)):
        action = Gio.SimpleAction.new(name, GLib.VariantType.new("s"))
        action.connect("activate", callback)
        application.add_action(action)
    application.connect("activate", activate)
    if args.link is not None or windows_file is not None or app_list is not None or package_file is not None or \
            (args.page is not None and not args.first_run):
        try:
            application.register(None)
        except GLib.Error as exc:
            print(exc.message, file=sys.stderr)
            return 1
        if application.get_is_remote():
            if args.link is not None:
                application.activate_action("open-link", GLib.Variant("s", args.link))
            elif windows_file is not None:
                application.activate_action("open-windows-file", GLib.Variant("s", windows_file))
            elif app_list is not None:
                application.activate_action("open-app-list", GLib.Variant("s", app_list))
            elif package_file is not None:
                application.activate_action("open-package-file", GLib.Variant("s", package_file))
            else:
                application.activate_action("show-page", GLib.Variant("s", args.page))
            connection = application.get_dbus_connection()
            if connection is not None:
                connection.flush_sync(None)
            return 0
    return application.run([sys.argv[0]])
