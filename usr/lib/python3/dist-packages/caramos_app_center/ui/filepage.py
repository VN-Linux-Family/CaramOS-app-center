"""The page an installer file opens (double-clicking a .deb or an AppImage, caramos-app-center-file.desktop), as an app
page of Find apps: what the file says about the app (local_files.py), what installing it would do here, and the
App Center's own version of the same app first when the catalog has one, as it updates by itself.

    .deb        Install (or Reinstall, Upgrade, Downgrade with a warning, against the installed version) through the
                helper's deb-install, which lets apt-get bring what the app needs. Removed from Installed like any app.
    AppImage    Install (into /opt/caramos-apps/file-<name>, with a menu entry: helper appimage-install) or Try it
                (runs once from where it is, nothing installed).

The window (ui/window.py, "Installer files") reads the file in a thread and builds the page with these functions.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass

from gi.repository import Adw, Gtk

from ..i18n import _, ngettext

from .. import local_files, ubuntu
from ..catalog import App
from ..local_files import DEB_DOWNGRADE, DEB_NEW, DEB_SAME, DEB_UPGRADE
from ..plan import format_size
from .common import (app_icon, boxed_list, clamp, label, page_box, page_title, paragraph, scrolled, secondary, section,
                     source_label, themed_image)
from .detail import website_list
from .dialogs import details_list

MB = 1000 * 1000
ICON_SIZE = 40
# The sentence of the catalog's version, by where it comes from (App.source).
TWIN_SOURCES = ("vendor-apt", "vendor-deb", "vendor-appimage", "vendor-archive", "vendor-flatpak", "cli")


@dataclass(frozen=True)
class FileLook:
    """What the page shows. deb or image: what the file is (one of them); plan: what installing a .deb would do here;
    installed_version / relation: an AppImage installed earlier from a file of the same name (local_install state);
    twin: the catalog's own version of the app, and whether it is installed; blocked: the file is a kernel, a driver or
    a part of the Update Center, which the App Center never installs; fuse_missing: the AppImage needs FUSE 2, which
    the computer lacks (Install adds it; Try it runs it unpacked); has_launcher: it is installed and opens from the menu
    (launcher_id)."""

    path: str
    app: App
    deb: local_files.DebFile | None = None
    plan: local_files.DebPlan | None = None
    image: local_files.AppImageFile | None = None
    installed_version: str = ""
    relation: str = DEB_NEW
    twin: App | None = None
    twin_installed: bool = False
    blocked: bool = False
    fuse_missing: bool = False
    launcher_id: str = ""

    @property
    def kind(self) -> str:
        return "deb" if self.deb is not None else "appimage"

    @property
    def version(self) -> str:
        if self.deb is not None:
            return self.deb.version
        return self.image.version if self.image is not None else ""

    @property
    def size(self) -> int:
        item = self.deb or self.image
        return item.size if item is not None else 0

    @property
    def problem(self) -> str:
        """Why it cannot be installed: "blocked", "architecture", "unmet", "would-remove", or ""."""

        if self.blocked:
            return "blocked"
        return self.plan.problem if self.plan is not None else ""


def install_label(relation: str) -> str:
    """The main button: one name for each choice, through its whole flow (DESIGN.md)."""

    return {DEB_SAME: _("Reinstall"), DEB_UPGRADE: _("Upgrade"), DEB_DOWNGRADE: _("Downgrade")}.get(relation,
                                                                                                  _("Install"))


def relation_text(look: FileLook) -> str:
    """What the computer has of the app now, or ""."""

    installed = look.plan.installed_version if look.plan is not None else look.installed_version
    if look.relation == DEB_SAME and not look.version:   # an AppImage that does not say its version
        return _("Installed on this computer.")
    if look.relation == DEB_SAME:
        return _("Version %s of this app is installed already.") % look.version
    if look.relation == DEB_UPGRADE:
        return _("Version %(installed)s is installed. This file is newer: %(version)s.") % {
            "installed": installed, "version": look.version}
    if look.relation == DEB_DOWNGRADE:
        return _("Version %(installed)s is installed, newer than this file (%(version)s). Going back to an older "
                 "version can break the app or lose what the newer one saved.") % {
            "installed": installed, "version": look.version}
    return ""


def size_sentence(look: FileLook) -> str:
    size = format_size(max(1, round(look.size / MB)))
    if look.deb is not None and look.deb.installed_kb:
        return _("The file is %(size)s, about %(installed)s once installed.") % {
            "size": size, "installed": format_size(max(1, round(look.deb.installed_kb * 1024 / MB)))}
    return _("The file is %s.") % size


def extra_sentence(plan: local_files.DebPlan) -> str:
    if not plan.extra:
        return _("Nothing else: the computer has everything it needs.")
    return ngettext("It also installs %d part it needs from the software sources.",
                    "It also installs %d parts it needs from the software sources.", len(plan.extra)) % len(plan.extra)


def problem_text(look: FileLook) -> str:
    problem = look.problem
    if problem == "blocked":
        return _("The App Center does not install this file: CaramOS installs the Linux kernel and drivers with the "
                 "system updates, and Driver Check installs graphics drivers.")
    if problem == "architecture":
        arch = look.deb.architecture if look.deb is not None else ""
        return _("This file is made for another kind of computer (%s), so it cannot be installed.") % arch
    if problem == "unmet":
        text = _("The software sources do not have everything this app needs, so it cannot be installed.")
        number = ubuntu.NUMBERS.get(ubuntu.codename(), "")
        if number:
            text += " " + _("A version made for Ubuntu %s may work.") % number
        return text
    if problem == "would-remove":
        return _("Installing this file would remove other software, so the App Center does not install it.")
    return ""


def notes(look: FileLook) -> list[str]:
    """The sentences under "Before you install", most important first."""

    found = []
    if look.kind == "deb":
        found.append(_("The App Center does not know where this file comes from. Install it only if you trust the "
                       "site you downloaded it from: its installer runs with administrator rights."))
        if look.deb is not None and look.deb.adds_source:
            found.append(_("This file also adds the developer's own software source: from then on, new versions of "
                           "the app come with the computer's updates."))
        if look.deb is not None and not look.deb.has_launcher:
            found.append(_("It adds nothing to the menu: it may be a terminal command or a part other software "
                           "needs."))
    else:
        found.append(_("The App Center does not know where this file comes from and has not tried the app. Install "
                       "or try it only if you trust the site you downloaded it from."))
        found.append(_("Installed, it opens from the menu like other apps. It does not update by itself: to update "
                       "it, open a newer file the same way."))
        if look.fuse_missing:
            found.append(_("It needs FUSE 2 to start, which this computer lacks: Install adds it."))
    return found


def _info_row(title: str, text: str) -> Gtk.ListBoxRow:
    row = Gtk.ListBoxRow(activatable=False)
    row.add_css_class("text-row")
    column = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
    column.append(label(title, "row-title"))
    column.append(secondary(text))
    row.set_child(column)
    return row


def _button(text: str, on_clicked: Callable[[], None], *css: str) -> Gtk.Button:
    button = Gtk.Button(label=text, valign=Gtk.Align.CENTER)
    for css_class in css:
        button.add_css_class(css_class)
    if not {"suggested-action", "destructive-action", "flat"} & set(css):
        button.add_css_class("tinted")   # DESIGN.md: the other buttons light green, the main one forest green
    button.connect("clicked", lambda _button: on_clicked())
    return button


def twin_title(twin: App) -> str:
    if twin.source in TWIN_SOURCES:
        return _("The developer's version updates by itself")
    if twin.source == "flathub":
        return _("The Flathub version updates by itself")
    return _("The version of the software sources updates by itself")


def _twin_section(look: FileLook, on_twin: Callable[[App], None]) -> Gtk.Box:
    twin = look.twin
    listbox = boxed_list()
    row = Gtk.ListBoxRow(activatable=True)
    row.add_css_class("app-row")
    box = Gtk.Box(spacing=12)
    box.append(app_icon(twin, ICON_SIZE))
    column = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2, valign=Gtk.Align.CENTER, hexpand=True)
    column.append(label(twin.name, "row-title", lines=1))
    column.append(secondary(_("Source: %s.") % source_label(twin.source), lines=2))
    box.append(column)
    if look.twin_installed:
        status = secondary(_("Installed"), wrap=False, xalign=1.0)
        status.set_valign(Gtk.Align.CENTER)
        box.append(status)
    arrow = themed_image("go-next-symbolic")
    arrow.set_valign(Gtk.Align.CENTER)
    box.append(arrow)
    row.set_child(box)
    row.set_tooltip_text(_("See %s") % twin.name)
    listbox.append(row)
    listbox.connect("row-activated", lambda _list, _row: on_twin(twin))
    if look.twin_installed:
        text = _("The App Center has installed %s already, from a source that keeps it up to date. You do not need "
                 "this file.") % twin.name
    else:
        text = _("The App Center has %s from a source that keeps it up to date. Install that one rather than this "
                 "file.") % twin.name
    return section(twin_title(twin), listbox, description=text)


def file_page(look: FileLook, *, on_install: Callable[[], None], on_try: Callable[[], None],
              on_twin: Callable[[App], None], on_open: Callable[[], None], on_remove: Callable[[], None],
              on_later: Callable[[], None]) -> Gtk.Widget:
    """The page of an installer file, with its buttons at the bottom: Later and Install (the main one, unless the
    catalog's version is offered first), Try it for an AppImage, Remove and Open once it is installed."""

    column = page_box()
    head = Gtk.Box(spacing=16)
    icon = app_icon(look.app, 64)
    icon.set_valign(Gtk.Align.START)
    head.append(icon)
    texts = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4, valign=Gtk.Align.CENTER, hexpand=True)
    texts.append(page_title(look.app.name))
    texts.append(secondary(_("From the file %s") % (look.deb or look.image).file_name, lines=2))
    summary = look.app.summary_text()
    if summary:
        texts.append(paragraph(label(summary, "paragraph")))
    head.append(texts)
    column.append(head)

    if look.twin is not None:
        column.append(_twin_section(look, on_twin))

    facts = boxed_list()
    facts.append(_info_row(_("Version"), look.version or _("The file does not say.")))
    maker = look.deb.maker if look.deb is not None else ""
    facts.append(_info_row(_("Made by"), maker or _("The file does not say.")))
    facts.append(_info_row(_("Size"), size_sentence(look)))
    if look.plan is not None and not look.problem:
        facts.append(_info_row(_("Also installs"), extra_sentence(look.plan)))
    column.append(section(_("About this file"), facts))
    description = look.deb.description if look.deb is not None else ""
    if description:
        column.append(paragraph(label(description, "paragraph")))

    before = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
    before.append(label(_("Before you install"), "section-title", heading=True))
    for sentence in filter(None, (problem_text(look), relation_text(look), *notes(look))):
        before.append(paragraph(label(sentence, "paragraph")))
    column.append(before)
    details = []
    if look.plan is not None and look.plan.extra and not look.problem:
        details.append(_("Packages: %s") % ", ".join(look.plan.extra))
    if look.plan is not None and look.plan.details:
        details.append(look.plan.details)
    if details:
        column.append(details_list("\n\n".join(details)))
    if look.deb is not None and look.deb.homepage:
        column.append(website_list(look.deb.homepage))

    bar = Gtk.Box(spacing=12)
    bar.add_css_class("action-bar")
    installed = look.relation == DEB_SAME
    if look.problem:
        hint = secondary(_("It cannot be installed."), lines=1)
    elif installed:
        hint = label(_("Installed on this computer."), "row-title", lines=1)
    else:
        hint = secondary(_("From a downloaded file, %s.") % format_size(max(1, round(look.size / MB))), lines=1)
    hint.set_hexpand(True)
    bar.append(hint)
    twin_first = look.twin is not None and not look.problem
    if look.problem:
        bar.append(_button(_("Close"), on_later, "suggested-action"))
    else:
        if installed:
            bar.append(_button(_("Remove"), on_remove))
        elif not twin_first:
            bar.append(_button(_("Later"), on_later))
        if look.kind == "appimage" and not installed:
            bar.append(_button(_("Try it"), on_try))
        main = install_label(look.relation)
        if look.relation == DEB_NEW and look.kind == "appimage":
            main = _("Install")
        if installed and look.launcher_id:   # installed: Open comes first, the catalog's version stays above
            bar.append(_button(main, on_install))
            bar.append(_button(_("Open"), on_open, "suggested-action"))
        elif twin_first:
            bar.append(_button(_("Install from the file") if look.relation == DEB_NEW else main, on_install))
            bar.append(_button(_("See %s") % look.twin.name, lambda: on_twin(look.twin), "suggested-action"))
        elif look.relation == DEB_DOWNGRADE:
            bar.append(_button(main, on_install))   # asks first (window.py), and is not the button to press
        else:
            bar.append(_button(main, on_install, "suggested-action"))

    view = Adw.ToolbarView(bottom_bar_style=Adw.ToolbarStyle.RAISED_BORDER)
    view.add_top_bar(Adw.HeaderBar())
    view.set_content(scrolled(clamp(column)))
    view.add_bottom_bar(clamp(bar))
    return view


def file_loading_page() -> Gtk.Widget:
    box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=16, valign=Gtk.Align.CENTER)
    box.append(Gtk.Spinner(spinning=True, width_request=32, height_request=32))
    box.append(label(_("Reading the file…"), "dim-label", xalign=0.5))
    view = Adw.ToolbarView()
    view.add_top_bar(Adw.HeaderBar())
    view.set_content(box)
    return view


def file_error_page(kind: str, file_name: str, on_close: Callable[[], None]) -> Gtk.Widget:
    """A file the App Center cannot read: cut short, broken, gone, or not an installer it knows."""

    if kind == "missing":
        title = _("The file is gone")
        text = _("%s was moved or deleted. Open it again from where it is now.") % file_name
    elif kind == "unknown":
        title = _("Not an installer the App Center knows")
        text = _("%s is not a .deb file or an AppImage.") % file_name
    else:
        title = _("The file cannot be read")
        text = _("%s may not have finished downloading, or it is damaged. Download it again.") % file_name
    page = Adw.StatusPage(icon_name="dialog-warning-symbolic", title=title, description=text)
    button = Gtk.Button(label=_("Close"), halign=Gtk.Align.CENTER)
    button.add_css_class("pill")
    button.add_css_class("suggested-action")
    button.connect("clicked", lambda _button: on_close())
    page.set_child(button)
    view = Adw.ToolbarView()
    view.add_top_bar(Adw.HeaderBar())
    view.set_content(page)
    return view
