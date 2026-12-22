"""The window's sidebar (spec 7.1): the four sections, the number of app updates once it is known, the menu, and
at the bottom the job that is running (spec 7.9), which opens the section it belongs to when clicked."""

from __future__ import annotations

from collections.abc import Callable

from gi.repository import Adw, Gio, Gtk

from ..i18n import _

from .. import problem
from .common import label, open_uri, quiet_while_open, scrolled, secondary
from .jobs import JobState

SECTIONS = ("suggest", "search", "requests", "help", "installed", "updates", "history", "startup", "running", "system", "cleanup",
            "lists")
SECTION_ICONS = {"suggest": "starred-symbolic", "search": "system-search-symbolic", "requests": "dialog-question-symbolic",
                 "help": "system-users-symbolic",
                 "installed": "view-app-grid-symbolic", "updates": "software-update-available-symbolic",
                 "startup": "system-run-symbolic", "running": "utilities-system-monitor-symbolic",
                 "system": "applications-system-symbolic", "history": "document-open-recent-symbolic",
                 "cleanup": "user-trash-symbolic", "lists": "document-save-symbolic"}
# The first section of each group of the sidebar: a thin line above it, no title (owner 2026-12-11: a title such as
# "This computer" says nothing to people).
GROUPS = frozenset({"installed"})


def section_title(section: str) -> str:
    return {"suggest": _("Suggestions"), "search": _("Find apps"), "requests": _("Ask for an app"),
            "help": _("Help others find"),
            "installed": _("Installed"),
            "updates": _("Updates"), "startup": _("Startup apps"), "running": _("Running now"),
            "system": _("System parts"), "history": _("History"), "cleanup": _("Cleanup"), "lists": _("Back up apps")}[section]


SOURCE_URL = "https://github.com/VN-Linux-Family/CaramOS-app-center"
LICENCE_FILE = "/usr/share/common-licenses/GPL-3"   # base-files


def _open_licence(button: Gtk.Button) -> None:
    """The GPL's text in the text editor (a file: Gtk.UriLauncher opens no file: URI)."""

    root = button.get_root()
    Gtk.FileLauncher.new(Gio.File.new_for_path(LICENCE_FILE)).launch(root if isinstance(root, Gtk.Window) else None,
                                                                     None, None, None)


def about_dialog() -> Adw.Dialog:
    """Name, version, maker and the licence, in the App Center's own words. Not Adw.AboutDialog: libadwaita draws the
    licence, links and comments as rows of its own ("Legal", "Details") that have no Vietnamese (owner check 13/12),
    and without them it showed no licence (round 2)."""

    box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6, margin_start=24, margin_end=24, margin_bottom=24,
                  halign=Gtk.Align.CENTER)
    box.append(Gtk.Image(icon_name="caramos-app-center", pixel_size=96, margin_bottom=12))
    box.append(label(_("CaramOS App Center"), "title-2", xalign=0.5, heading=True))
    box.append(secondary("Vietnam Linux Family", wrap=False, xalign=0.5))
    box.append(secondary(_("Version %s") % problem._version(), wrap=False, xalign=0.5))
    licence = label(_("Free software: you may use, share and change it under the GNU General Public License, version 3 "
                      "or later. It comes with no warranty."), xalign=0.5, lines=0)
    licence.set_justify(Gtk.Justification.CENTER)
    licence.set_max_width_chars(44)
    licence.set_margin_top(12)
    box.append(licence)
    links = Gtk.Box(spacing=6, halign=Gtk.Align.CENTER, margin_top=6)
    for text, opener in ((_("Read the licence"), _open_licence), (_("Source code"), lambda b: open_uri(b, SOURCE_URL))):
        button = Gtk.Button(label=text)
        button.add_css_class("flat")
        button.connect("clicked", opener)
        links.append(button)
    box.append(links)
    view = Adw.ToolbarView(content=box)
    view.add_top_bar(Adw.HeaderBar(show_title=False))
    return Adw.Dialog(title=_("About"), child=view, content_width=420)


class Sidebar(Gtk.Box):
    def __init__(self, *, on_section: Callable[[str], None], on_job_clicked: Callable[[], None],
                 account: Gtk.Widget | None = None, on_chosen: Callable[[str], None] | None = None) -> None:
        """account: the account button (ui/account.py), at the bottom, above the running job. on_chosen: a row clicked
        or Enter pressed on it, after on_section; a row the arrow keys only pass is shown by on_section alone."""

        super().__init__(orientation=Gtk.Orientation.VERTICAL)
        self.on_section = on_section
        self.on_chosen = on_chosen
        self.on_job_clicked = on_job_clicked
        # Set while the window selects a row itself, so it is not told about it again.
        self._selecting = False

        self.listbox = Gtk.ListBox(selection_mode=Gtk.SelectionMode.SINGLE)
        self.listbox.add_css_class("navigation-sidebar")
        self.count = secondary("", wrap=False)
        self.count.set_visible(False)
        # Answers to "Ask for an app" and comments on those requests not seen yet; how many requests of others wait.
        self.request_count = secondary("", wrap=False)
        self.request_count.set_visible(False)
        self.help_count = secondary("", wrap=False)
        self.help_count.set_visible(False)
        self.rows: dict[str, Gtk.ListBoxRow] = {}
        # A line above a group's first section, in a row that cannot be chosen (a header function of the list
        # crashed GTK when windows were made and destroyed one after another, in the tests).
        self.headings: list[Gtk.ListBoxRow] = []
        for section in SECTIONS:
            if section in GROUPS:
                line = Gtk.Separator(valign=Gtk.Align.CENTER, margin_start=6, margin_end=6)
                row = Gtk.ListBoxRow(child=line, selectable=False, activatable=False, focusable=False,
                                     can_target=False)
                row.add_css_class("group-line")
                row.section = ""
                self.headings.append(row)
                self.listbox.append(row)
            box = Gtk.Box(spacing=12)
            # A symbolic icon before each section, as in caramos-looks (owner 2026-12-11: every CaramOS app like it).
            box.append(Gtk.Image(icon_name=SECTION_ICONS[section]))
            title = label(section_title(section), lines=1)
            title.set_hexpand(True)
            box.append(title)
            if section == "updates":
                box.append(self.count)
            if section == "requests":
                box.append(self.request_count)
            if section == "help":
                box.append(self.help_count)
            row = Gtk.ListBoxRow(child=box)
            row.section = section
            self.rows[section] = row
            self.listbox.append(row)
        self.listbox.connect("row-selected", self._on_row_selected)
        # Choosing the section that is already chosen shows it again on a narrow window, where it is a page.
        self.listbox.connect("row-activated", self._on_row_activated)

        # Saving and installing app lists have their section (App lists); the menu keeps About.
        menu = Gio.Menu()
        menu.append(_("About"), "win.about")
        header = Adw.HeaderBar()
        header.set_title_widget(Adw.WindowTitle(title=_("App Center")))
        header.pack_end(quiet_while_open(Gtk.MenuButton(icon_name="open-menu-symbolic", menu_model=menu,
                                                        tooltip_text=_("Menu"))))

        view = Adw.ToolbarView(vexpand=True)
        view.add_top_bar(header)
        view.set_content(scrolled(self.listbox))
        self.append(view)
        if account is not None:
            self.append(Gtk.Separator())
            self.append(account)
        # Below the toolbar view rather than one of its bottom bars: AdwToolbarView sizes those for one line, so the
        # second line of a waiting message was cut off.
        self.append(self._job_bar())

    def _job_bar(self) -> Gtk.Widget:
        self.job_title = label("", "row-title", lines=1)
        self.job_spinner = Gtk.Spinner(visible=False)
        self.job_bar = Gtk.ProgressBar(hexpand=True, valign=Gtk.Align.CENTER)
        self.job_percent = secondary("", wrap=False)
        progress = Gtk.Box(spacing=8)
        progress.append(self.job_spinner)
        progress.append(self.job_bar)
        progress.append(self.job_percent)
        self.job_message = secondary("", lines=2)
        self.job_message.set_visible(False)
        column = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        column.append(self.job_title)
        column.append(progress)
        column.append(self.job_message)
        self.job_button = Gtk.Button(child=column, visible=False, margin_start=6, margin_end=6, margin_top=6,
                                     margin_bottom=6)
        self.job_button.add_css_class("flat")
        self.job_button.connect("clicked", lambda _button: self.on_job_clicked())
        return self.job_button

    def select(self, section: str) -> None:
        row = self.rows[section]
        if self.listbox.get_selected_row() is row:
            return
        self._selecting = True
        try:
            self.listbox.select_row(row)
        finally:
            self._selecting = False

    def set_update_count(self, n: int) -> None:
        self.count.set_label(str(n))
        self.count.set_visible(n > 0)

    def set_request_count(self, n: int) -> None:
        self.request_count.set_label(str(n))
        self.request_count.set_visible(n > 0)

    def set_help_count(self, n: int) -> None:
        self.help_count.set_label(str(n))
        self.help_count.set_visible(n > 0)

    def set_job(self, state: JobState | None) -> None:
        shown = state is not None and not state.quiet
        self.job_button.set_visible(shown)
        if not shown:
            self.job_spinner.set_spinning(False)
            return
        self.job_title.set_label(state.title)
        # The picker's install page shows how far it is (steps 0): here only that it works.
        own_page = state.steps == 0
        self.job_spinner.set_visible(own_page)
        self.job_spinner.set_spinning(own_page)
        self.job_bar.set_visible(not own_page)
        self.job_percent.set_visible(not own_page)
        if not own_page:
            self.job_bar.set_fraction(state.percent / 100)
            self.job_percent.set_label(f"{state.percent}%")
        self.job_message.set_label(state.message)
        self.job_message.set_visible(bool(state.message))

    def _on_row_activated(self, _listbox, row) -> None:
        if row.section:
            self.on_section(row.section)
            if self.on_chosen is not None:
                self.on_chosen(row.section)

    def _on_row_selected(self, _listbox, row) -> None:
        if row is not None and not self._selecting:
            self.on_section(row.section)
