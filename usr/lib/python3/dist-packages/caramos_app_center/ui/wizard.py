"""First-run app picker: one page with nothing ticked and the install bar at the bottom.

Each step of the catalog is a group that folds, all folded when the page opens, in one boxed list. A folded group
says how many apps it holds, how many are installed and how many are selected. Open, it has the step's sentence
and link, then its apps: radio buttons when the step takes one app, check boxes when it takes any. Installed apps
are not choices: their rows say so, and the ones the App Center installs have a Remove button. A row's info button
shows what the app is good at and what to know about it. Ticking an app with a warning (the digital signature tools)
first asks Cancel / Learn more / Install; it stays ticked only on Install.

A suggested app the user unticks is not ticked again at the next open (picker_memory.py, ticket H-1253); "Untick
all" at the top unticks everything at once, in closed groups too. "Find other apps" under the title calls on_find(),
and a printable key typed anywhere on the page (not in a text box) calls on_type(that character): the window opens
Find apps for both.
"""

from __future__ import annotations

from collections.abc import Callable

from gi.repository import Adw, Gdk, Gtk

from ..i18n import _, ngettext

from .. import firstrun
from ..catalog import App, Catalog, Step, localized
from ..picker_memory import PickerMemory
from ..plan import Plan, default_selection, format_size, group_summary, make_plan, suggested_ids
from .common import boxed_list, clamp, label, link_label, logo, page_box, page_title, paragraph, scrolled, secondary
from .detail import detail_dialog
from .rows import ChoiceRow, InstalledRow, NoneRow
from .warning import ask_before_install, needs_asking

Ask = Callable[[Gtk.Widget, App, Callable[[bool], None]], None]


class WizardView(Adw.Bin):
    def __init__(self, catalog: Catalog, installed: set[str], *, on_install: Callable[[list[str]], None],
                 on_remove: Callable[[App], None], on_finish: Callable[[], None],
                 on_later: Callable[[], None] | None, selection: dict[str, set[str]] | None = None,
                 agreed: set[str] | None = None, ask: Ask = ask_before_install,
                 memory: PickerMemory | None = None, on_find: Callable[[], None] | None = None,
                 on_type: Callable[[str], None] | None = None, expanded: set[str] | None = None) -> None:
        super().__init__()
        self.catalog = catalog
        self.installed = installed
        self.on_install = on_install
        self.on_remove = on_remove
        self.on_finish = on_finish
        self.on_find = on_find
        self.on_type = on_type
        # The apps whose warning the user answered with Install (the window keeps the set, so a picker built again
        # after a removal does not ask twice), and how to ask (a test answers without a dialog).
        self.agreed = agreed if agreed is not None else set()
        self.ask = ask
        # The suggestions this account unticked before (the window gives its file; without one nothing is kept), and
        # which apps are suggestions: only those are remembered.
        self.memory = memory if memory is not None else PickerMemory()
        self.suggested = suggested_ids(catalog)
        # Each step's choice rows and its "Not now" row, for Untick all.
        self.choice_rows: dict[str, list[ChoiceRow]] = {step.id: [] for step in catalog.steps}
        self.none_rows: dict[str, NoneRow] = {}
        # Each step's folding group; the ones in `expanded` start open (the window gives the open ones when it
        # builds the page again).
        self.groups: dict[str, Adw.ExpanderRow] = {}
        self.expanded = expanded if expanded is not None else set()
        # The choices made before an app was removed stay, without what is installed now.
        if selection is None:
            self.selection = default_selection(catalog, installed, self.memory.unticked)
        else:
            self.selection = {step.id: {app_id for app_id in selection.get(step.id, set()) if app_id not in installed}
                              for step in catalog.steps}
        # Nothing with a warning is ticked unless the user agreed to it.
        for chosen in self.selection.values():
            chosen -= {app_id for app_id in chosen if needs_asking(catalog.app(app_id), self.agreed)}

        header = Adw.HeaderBar()
        header.set_title_widget(Adw.WindowTitle(title=_("Choose apps for this computer")))
        if on_later is not None:
            # Autostart only: a picker the user opened closes with the window button.
            later = Gtk.Button(label=_("Later"))
            later.set_tooltip_text(_("Close now and ask again at the next login"))
            later.connect("clicked", lambda _button: on_later())
            header.pack_end(later)

        # The bar first: building the sections ticks the choices, which updates it.
        bar = self._bar()
        content = page_box()
        content.append(self._intro())
        groups = boxed_list()
        for step in catalog.steps:
            groups.append(self._group(step))
        groups.set_margin_top(4)
        content.append(groups)

        view = Adw.ToolbarView(bottom_bar_style=Adw.ToolbarStyle.RAISED_BORDER)
        view.add_top_bar(header)
        view.set_content(scrolled(clamp(content)))
        view.add_bottom_bar(bar)
        self.set_child(view)
        # Typing anywhere on the page, outside a text box, looks for that app in Find apps.
        keys = Gtk.EventControllerKey(propagation_phase=Gtk.PropagationPhase.BUBBLE)
        keys.connect("key-pressed", self._on_key)
        self.add_controller(keys)
        self._sync_bar()

    # Page parts ------------------------------------------------------------------------------

    def _intro(self) -> Gtk.Widget:
        box = Gtk.Box(spacing=16)
        image = logo(48)
        image.set_valign(Gtk.Align.START)
        box.append(image)
        texts = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4, hexpand=True)
        texts.append(page_title(_("Pick the apps you need")))
        if firstrun.is_live_session():
            texts.append(paragraph(secondary(_("You are trying CaramOS from the USB: apps installed now are lost when the "
                                     "computer turns off. Install CaramOS to keep them."), "paragraph")))
        # Untick all, to clear every tick at once, and a link to Find apps for someone who knows the app they want
        # (ticket H-1253).
        actions = Gtk.Box(spacing=16, margin_top=8)
        self.untick_button = Gtk.Button(label=_("Untick all"), valign=Gtk.Align.CENTER)
        # DESIGN.md: the other buttons light green, the main one forest green.
        self.untick_button.add_css_class("tinted")
        self.untick_button.set_tooltip_text(_("Untick every app you ticked."))
        self.untick_button.connect("clicked", self._on_untick_all)
        actions.append(self.untick_button)
        find = Gtk.Button(label=_("Find other apps"), valign=Gtk.Align.CENTER, halign=Gtk.Align.START)
        find.add_css_class("flat")
        find.connect("clicked", lambda _button: self.on_find() if self.on_find is not None else None)
        actions.append(find)
        texts.append(actions)
        box.append(texts)
        return box

    def _group(self, step: Step) -> Adw.ExpanderRow:
        # The title is catalog text: shown as it is, never read as markup.
        group = Adw.ExpanderRow(title=localized(step.title), title_lines=0, subtitle_lines=0, use_markup=False)
        group.set_expanded(step.id in self.expanded)
        self.groups[step.id] = group
        # A step with a page of its own (the digital signatures) links it first, then the apps.
        rows: list[Gtk.ListBoxRow] = []
        if step.link is not None:
            uri = step.link.url_text()
            first = Gtk.ListBoxRow(activatable=False, selectable=False)
            first.add_css_class("text-row")
            first.set_child(link_label("", step.link.label_text(), uri, "secondary-text", "secondary",
                                       tooltip=_("Open %s in the web browser") % uri.split("://", 1)[-1]))
            group.add_row(first)
            rows.append(first)
        # The check boxes and the space where an installed app has none are one column.
        checks = Gtk.SizeGroup(mode=Gtk.SizeGroupMode.HORIZONTAL)
        single = step.choice == "single"
        radio: Gtk.CheckButton | None = None
        chosen = self.selection[step.id]
        for app_id in step.apps:
            app = self.catalog.app(app_id)
            if app_id in self.installed or app.preinstalled:
                rows.append(InstalledRow(app, None if app.preinstalled else self.on_remove, check_sizes=checks))
                group.add_row(rows[-1])
                continue
            row = ChoiceRow(app, single=single, group=radio if single else None, active=app_id in chosen,
                            on_info=self._show_info, check_sizes=checks)
            if single and radio is None:
                radio = row.check
            row.check.connect("toggled", self._on_toggled, step, app_id)
            self.choice_rows[step.id].append(row)
            group.add_row(row)
            rows.append(row)
        if single and step.allow_none:
            none_row = NoneRow(_("Not now"), group=radio, active=not chosen, check_sizes=checks)
            self.none_rows[step.id] = none_row
            group.add_row(none_row)
            rows.append(none_row)
        # The expander keeps its rows in a list of their own; a click on a row activates that list.
        if rows:
            rows[0].get_parent().connect("row-activated", self._on_row_activated)
        self._sync_group(step)
        return group

    def _sync_group(self, step: Step) -> None:
        """The folded group's second line: how many apps, installed and selected."""

        installed = sum(1 for app_id in step.apps
                        if app_id in self.installed or self.catalog.app(app_id).preinstalled)
        self.groups[step.id].set_subtitle(group_summary(len(step.apps), len(self.selection[step.id]), installed))

    def expanded_steps(self) -> set[str]:
        """The ids of the groups that are open now."""

        return {step_id for step_id, group in self.groups.items() if group.get_expanded()}

    def _on_key(self, _controller, keyval: int, _keycode: int, state: Gdk.ModifierType) -> bool:
        """A printable key (not a space) with no Control, Alt or Super, and no text box focused: look for it."""

        if self.on_type is None:
            return False
        if state & (Gdk.ModifierType.CONTROL_MASK | Gdk.ModifierType.ALT_MASK | Gdk.ModifierType.SUPER_MASK):
            return False
        char = chr(Gdk.keyval_to_unicode(keyval) or 0)
        if not char.isprintable() or char.isspace():
            return False
        root = self.get_root()
        if root is not None and isinstance(root.get_focus(), Gtk.Editable):
            return False
        self.on_type(char)
        return True

    def _bar(self) -> Gtk.Widget:
        inner = Gtk.Box(spacing=18)
        inner.add_css_class("action-bar")
        totals = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2, hexpand=True, valign=Gtk.Align.CENTER)
        # One line: the bar does not grow for wrapped text, so a narrow window ends it with "…".
        self.total_label = label("", "row-title", lines=1)
        totals.append(self.total_label)
        inner.append(totals)
        self.install_button = Gtk.Button(valign=Gtk.Align.CENTER)
        self.install_button.add_css_class("suggested-action")
        self.install_button.connect("clicked", self._on_install_clicked)
        inner.append(self.install_button)
        # Same column as the page, so the text and the button line up with the lists.
        return clamp(inner)

    def _show_info(self, app: App) -> None:
        detail_dialog(app).present(self)

    # Selection and totals --------------------------------------------------------------------

    def selected_ids(self) -> list[str]:
        ids: list[str] = []
        for step in self.catalog.steps:
            ids.extend(app_id for app_id in step.apps if app_id in self.selection[step.id])
        return ids

    def _plan(self) -> Plan:
        return make_plan(self.catalog, self.selected_ids(), self.installed)

    def _sync_bar(self) -> None:
        plan = self._plan()
        count = len(plan.install)
        if count:
            self.total_label.set_label(ngettext("%(count)d app, about %(size)s", "%(count)d apps, about %(size)s",
                                                count) % {"count": count, "size": format_size(plan.total_mb)})
            self.install_button.set_label(ngettext("Install %d app", "Install %d apps", count) % count)
        else:
            self.total_label.set_label(_("No apps selected"))
            self.install_button.set_label(_("Done"))
        self.untick_button.set_sensitive(any(self.selection.values()))

    def _on_install_clicked(self, _button) -> None:
        ids = self._plan().ids
        if ids:
            self.on_install(ids)
        else:
            self.on_finish()

    def _on_row_activated(self, _listbox, row) -> None:
        if isinstance(row, (ChoiceRow, NoneRow)):
            row.activate_choice()

    def _on_toggled(self, check: Gtk.CheckButton, step: Step, app_id: str) -> None:
        chosen = self.selection[step.id]
        if check.get_active():
            chosen.add(app_id)
            if app_id in self.suggested:
                self.memory.tick(app_id)
            app = self.catalog.app(app_id)
            if needs_asking(app, self.agreed):
                self.ask(self, app, lambda install: self._on_answer(check, app_id, install))
        else:
            chosen.discard(app_id)
            if app_id in self.suggested:
                self.memory.untick(app_id)
        self._sync_group(step)
        self._sync_bar()

    def _on_untick_all(self, _button) -> None:
        """Untick every app; each suggestion is remembered by its toggle. A step that takes one app or none moves to
        "Not now"."""

        for step in self.catalog.steps:
            none_row = self.none_rows.get(step.id)
            for row in self.choice_rows[step.id]:
                if not row.check.get_active():
                    continue
                if none_row is not None:
                    none_row.check.set_active(True)
                else:
                    row.check.set_active(False)

    def _on_answer(self, check: Gtk.CheckButton, app_id: str, install: bool) -> None:
        """The user's answer to an app's warning: Install keeps it ticked; anything else unticks it."""

        if install:
            self.agreed.add(app_id)
        elif check.get_active():
            check.set_active(False)
