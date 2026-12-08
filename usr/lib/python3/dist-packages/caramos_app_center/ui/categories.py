"""The categories of Find apps as a compact grid of buttons: a small icon and the name, no count. A category the site
says has no apps is left out (shown_categories), here and in the dropdown."""

from __future__ import annotations

from collections.abc import Callable

import gi

gi.require_version("Gtk", "4.0")
from gi.repository import Gtk, Pango  # noqa: E402

from ..apps_api import SiteCategory  # noqa: E402
from .common import themed_image  # noqa: E402

# The icon names of each category, first choice first. An icon theme draws the first of them it has, so each list ends
# with a name Adwaita 46 (Ubuntu noble) has, and no two categories draw the same picture in Tela-circle, the theme of
# CaramOS: there "applications-education-symbolic" is the flask of Science and "applications-development-symbolic" a
# trowel.
CATEGORY_ICONS = {
    "network": ("applications-internet-symbolic", "web-browser-symbolic"),
    "development": ("utilities-terminal-symbolic",),
    "graphics": ("applications-graphics-symbolic",),
    "audiovideo": ("applications-multimedia-symbolic",),
    "office": ("applications-office-symbolic", "x-office-document-symbolic"),
    "game": ("applications-games-symbolic",),
    "system": ("applications-system-symbolic",),
    "education": ("accessories-dictionary-symbolic",),
    "security": ("security-high-symbolic",),
    "communication": ("chat-symbolic", "chat-message-new-symbolic"),
    "science": ("applications-science-symbolic",),
    "utility": ("applications-utilities-symbolic",),
}
# A category the App Center does not know yet: Tela-circle's "preferences-other-symbolic" is the gear of System.
OTHER_ICON = ("applications-other-symbolic", "preferences-other-symbolic")


def category_icon(slug: str) -> tuple[str, ...]:
    """The icon names of a category, for common.themed_image."""

    return CATEGORY_ICONS.get(slug, OTHER_ICON)


def shown_categories(categories: list[SiteCategory]) -> list[SiteCategory]:
    """The categories that have apps, in the site's order; one whose count the site did not tell shows."""

    return [category for category in categories if category.app_count != 0]


class CategoryGrid(Gtk.FlowBox):
    def __init__(self, categories: list[SiteCategory], on_open: Callable[[str], None]) -> None:
        super().__init__(homogeneous=True, selection_mode=Gtk.SelectionMode.NONE, min_children_per_line=2,
                         max_children_per_line=6, row_spacing=8, column_spacing=8)
        for category in shown_categories(categories):
            box = Gtk.Box(spacing=8)
            box.append(themed_image(*category_icon(category.slug)))
            name = Gtk.Label(label=category.name, xalign=0.0, hexpand=True, ellipsize=Pango.EllipsizeMode.END)
            box.append(name)
            button = Gtk.Button(child=box)
            button.update_property([Gtk.AccessibleProperty.LABEL], [category.name])
            button.connect("clicked", lambda _button, slug=category.slug: on_open(slug))
            self.append(button)
            # One keyboard stop per category, the button: the FlowBoxChild the grid wraps it in takes no focus of its
            # own (Enter on that one did nothing).
            button.get_parent().set_focusable(False)
