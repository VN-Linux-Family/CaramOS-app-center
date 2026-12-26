"""App tiles of Find apps: a grid of cards, each one a boxed list of one row. A tile shows the app's icon (48px), its
name, one line about it and where it is installed from ("Source: Flathub", common.source_label), and at the right
Install, "Installed", the download page or the job's progress. Install states change in place (AppTile.set_state), so
the grid is drawn again only for new data.
"""

from __future__ import annotations

from collections.abc import Callable

from gi.repository import Gtk

from ..i18n import _

from ..apps_api import SiteApp
from ..catalog import App
from .common import (JobProgress, app_icon, generic_icon, label, open_uri, secondary, source_caption, themed_image,
                     unavailable_status)

TILE_ICON_SIZE = 48
# A tile asks for this width. GTK 4.14's FlowBox counts how many tiles fit on a line from their natural width, so the
# labels have a tiny natural width of their own (they grow into the room): a long name never makes a tile wider, and
# the grid gets 1 column below 732 px, 2 from 732, 3 from 1104.
TILE_WIDTH = 360


class AppTile(Gtk.FlowBoxChild):
    """One app. Activating it (a click, Enter) opens the app's page; the button at the right installs it."""

    def __init__(self, name: str, summary: str, *, on_open: Callable[[], None], on_install: Callable[[], None],
                 installed: bool, job: tuple[str, int] | None = None, installable: bool = True, url: str = "",
                 icon: Gtk.Image | None = None, source: str = "", hint: str = "") -> None:
        """installable: the app can be installed from here; else url, when there is one, is its download page.
        job: (action, percent) while the app is being installed or removed. source: where it is installed from
        (common.source_label), when known. hint: the line instead of the source, for an app whose page offers more
        than one ("3 sources", sources.count_hint)."""

        super().__init__(width_request=TILE_WIDTH, valign=Gtk.Align.START)
        self.add_css_class("app-tile")
        self.name = name
        self.on_open = on_open
        self._on_install = on_install
        self._installable = installable
        self._url = url
        self.progress: JobProgress | None = None
        self._state: tuple[bool, tuple[str, int] | None, bool] | None = None
        box = Gtk.Box(spacing=12)
        self.icon = icon or generic_icon(TILE_ICON_SIZE)
        box.append(self.icon)
        column = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2, valign=Gtk.Align.CENTER, hexpand=True)
        title = label(name, "row-title", lines=1)
        column.append(title)
        texts = [title]
        if summary:
            texts.append(secondary(summary, lines=1))
            column.append(texts[-1])
        self.source = source
        if source:
            # An app on several sources says how many: its page lists them (the source's name would not fit next to it).
            texts.append(secondary(hint or source_caption(source), "caption", lines=1))
            column.append(texts[-1])
        for text in texts:
            text.set_max_width_chars(1)
        box.append(column)
        self.action = Gtk.Box(valign=Gtk.Align.CENTER)
        box.append(self.action)
        self.set_child(box)
        self.update_property([Gtk.AccessibleProperty.LABEL], [f"{name}. {summary}" if summary else name])
        self.set_state(installed, job)

    def set_state(self, installed: bool, job: tuple[str, int] | None, unavailable: bool = False) -> None:
        """Show what is true now at the right: the job's progress, else Installed, else the button. unavailable: the
        app cannot be installed on this computer (availability.py), which its page explains."""

        if (installed, job, unavailable) == self._state:
            return
        self._state = (installed, job, unavailable)
        if job is not None and self.progress is not None:
            self.progress.set_job(*job)
            return
        child = self.action.get_first_child()
        while child is not None:
            self.action.remove(child)
            child = self.action.get_first_child()
        self.progress = None
        if job is not None:
            self.progress = JobProgress(compact=True)
            self.progress.set_job(*job)
            self.action.append(self.progress)
        elif installed:
            status = secondary(_("Installed"), wrap=False, xalign=1.0)
            status.set_valign(Gtk.Align.CENTER)
            self.action.append(status)
        elif unavailable:
            self.action.append(unavailable_status())
        elif self._installable:
            self.action.append(self._button(_("Install"), self._on_install, _("Install %s") % self.name))
        elif self._url:
            self.action.append(self._button(_("Open the download page"), lambda: open_uri(self, self._url),
                                            _("Open the page of %s where it is downloaded") % self.name))

    @staticmethod
    def _button(text: str, on_clicked: Callable[[], None], tooltip: str) -> Gtk.Button:
        button = Gtk.Button(label=text, valign=Gtk.Align.CENTER, tooltip_text=tooltip)
        button.add_css_class("tinted")
        button.connect("clicked", lambda _button: on_clicked())
        return button


def site_tile(site: SiteApp, *, installed: bool, job: tuple[str, int] | None, on_open: Callable[[SiteApp], None],
              on_flathub: Callable[[SiteApp, str], None]) -> AppTile:
    """An app of the VNLF apps site: Install for a Flatpak, else its download page. An app of the Ubuntu archive
    (site.apt_package) installs too."""

    installable = bool(site.flatpak_id or site.apt_package)
    icon = None
    if site.icon_name and not site.icon_url:   # an archive app without a picture online: its theme icon, if any
        icon = themed_image(site.icon_name, "application-x-executable", size=TILE_ICON_SIZE)
        icon.set_valign(Gtk.Align.CENTER)
        icon.add_css_class("app-icon")
    source = "flathub" if site.flatpak_id else "ubuntu" if site.apt_package else ""
    tile = AppTile(site.name, site.short_desc, on_open=lambda: on_open(site), installed=installed, icon=icon,
                   job=job if installable else None, installable=installable, url=site.download_url or site.website_url,
                   on_install=lambda: on_flathub(site, "install"), source=source)
    tile.site = site
    return tile


def catalog_tile(app: App, *, installed: bool, job: tuple[str, int] | None, on_open: Callable[[App], None],
                 on_install: Callable[[App], None], hint: str = "", unavailable: bool = False) -> AppTile:
    """One of the App Center's own apps; the ones CaramOS comes with say Installed too. hint: how many sources its page
    offers, when more than one ("3 sources")."""

    tile = AppTile(app.name, app.summary_text(), on_open=lambda: on_open(app), installed=installed or app.preinstalled,
                   job=job, on_install=lambda: on_install(app), icon=app_icon(app, TILE_ICON_SIZE), source=app.source,
                   hint=hint)
    tile.set_state(installed or app.preinstalled, job, unavailable)
    tile.app = app
    return tile


class TileGrid(Gtk.FlowBox):
    """Tiles in 1 to 3 columns, as many as fit. Activating a tile calls its on_open."""

    def __init__(self) -> None:
        super().__init__(homogeneous=True, selection_mode=Gtk.SelectionMode.NONE, activate_on_single_click=True,
                         min_children_per_line=1, max_children_per_line=3, row_spacing=12, column_spacing=12)
        self.connect("child-activated", lambda _grid, tile: tile.on_open())
