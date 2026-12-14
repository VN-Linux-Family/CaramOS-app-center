"""The "Where to install from" section of a catalog app's page (owner 14/12): one row per source of the app
(sources.py), the recommended one first and chosen, each with a radio button, its name and one line about it, and
"Installed" at the right of the ones that are installed. The page's button at the right of the app's name acts on the
chosen row: Install it, Open or Remove it when it is installed, or switch the app to it from the installed source.
"""

from __future__ import annotations

from collections.abc import Callable

from gi.repository import Gtk

from ..i18n import _

from .. import sources as srcs
from ..catalog import App
from .common import boxed_list, label, secondary, section, source_label


def source_title(source: srcs.Source) -> str:
    """The row's name: where it comes from, as the "Source" label of a tile says it."""

    if source.key == srcs.FLATHUB_KEY:
        return source_label("flathub")
    if source.key == srcs.UBUNTU_KEY:
        return source_label("ubuntu")
    return source_label(source.app.source)


class SourceRow(Gtk.ListBoxRow):
    def __init__(self, source: srcs.Source, *, recommended: bool, group: Gtk.CheckButton | None,
                 installed: bool) -> None:
        super().__init__(activatable=True)
        self.source = source
        self.add_css_class("app-row")
        self.check = Gtk.CheckButton(valign=Gtk.Align.CENTER)
        if group is not None:
            self.check.set_group(group)
        title = source_title(source)
        if recommended:
            title = _("%s (recommended)") % title
        box = Gtk.Box(spacing=12)
        box.append(self.check)
        column = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2, valign=Gtk.Align.CENTER, hexpand=True)
        column.append(label(title, "row-title"))
        column.append(secondary(srcs.sentence(source)))
        box.append(column)
        if installed:
            status = secondary(_("Installed"), wrap=False, xalign=1.0)
            status.set_valign(Gtk.Align.CENTER)
            box.append(status)
        self.set_child(box)
        state = f". {_('Installed')}" if installed else ""
        self.check.update_property([Gtk.AccessibleProperty.LABEL], [f"{title}. {srcs.sentence(source)}{state}"])


class SourceChoice(Gtk.Box):
    """The section. on_changed(): the chosen row changed (the page's button then says what it does)."""

    def __init__(self, app: App, *, installed: set[str], on_changed: Callable[[], None]) -> None:
        super().__init__(orientation=Gtk.Orientation.VERTICAL)
        self.app = app
        self._on_changed = on_changed
        self.sources = srcs.rank(srcs.sources_of(app))
        self.installed = set(installed)
        # The key of the chosen row: the installed source when there is one, else the recommended one. Once the user
        # picks a row, newer facts reorder the rows but keep the pick.
        self.chosen_key = self._default_key()
        self.picked = False
        self.listbox = boxed_list()
        self.listbox.connect("row-activated", self._activated)
        self.append(section(_("Where to install from"), self.listbox,
                            description=_("The same app comes from more than one place. Pick one.")))
        self._fill()

    def _default_key(self) -> str:
        ranked = [s.key for s in self.sources]
        return next((key for key in ranked if key in self.installed), ranked[0])

    def _fill(self) -> None:
        child = self.listbox.get_first_child()
        while child is not None:
            self.listbox.remove(child)
            child = self.listbox.get_first_child()
        group = None
        self.rows: list[SourceRow] = []
        for index, source in enumerate(self.sources):
            row = SourceRow(source, recommended=index == 0, group=group, installed=source.key in self.installed)
            group = group or row.check
            row.check.set_active(source.key == self.chosen_key)
            row.check.connect("toggled", self._toggled, source.key)
            self.listbox.append(row)
            self.rows.append(row)

    def _activated(self, _listbox, row: SourceRow) -> None:
        # The row chosen already, picked again, is the user's pick too: newer facts do not move it.
        self.picked = True
        row.check.set_active(True)

    def _toggled(self, check: Gtk.CheckButton, key: str) -> None:
        if not check.get_active() or key == self.chosen_key:
            return
        self.chosen_key = key
        self.picked = True
        self._on_changed()

    @property
    def chosen(self) -> srcs.Source:
        return srcs.by_key(self.sources, self.chosen_key) or self.sources[0]

    def installed_sources(self) -> list[srcs.Source]:
        return [s for s in self.sources if s.key in self.installed]

    def set_facts(self, sources: list[srcs.Source]) -> None:
        """What Flathub and apt said about the sources: the rows again, in the order the facts give."""

        self.sources = srcs.rank(sources)
        if not self.picked:
            self.chosen_key = self._default_key()
        self._fill()
        self._on_changed()

    def set_installed(self, keys: set[str]) -> None:
        """An install or removal changed what is installed: the rows say it; an app just installed from the chosen
        row keeps it chosen, and one removed goes back to the recommended row unless the user picked one."""

        if keys == self.installed:
            return
        self.installed = set(keys)
        if not self.picked or self.chosen_key not in [s.key for s in self.sources]:
            self.chosen_key = self._default_key()
        self._fill()
