"""Updates (spec 7.5): what has a newer version, "Update all", the System parts page, the CaramOS row that opens the
Update Center, the history of what was updated, and "Check again". updates.py groups the scan's updates and
rowmodel.updates_steps and updates_text.py decide what to send and say; this file draws them and starts the jobs.

The computer still updates itself in the background; this page lets a person update right away. The page is the root of
its own NavigationView, so the System parts page can be pushed on it. The store (inventory_store.py) holds the scan:
the window asks it for the first look with the network when the section opens, and Check again asks again.
"""

from __future__ import annotations

from collections.abc import Callable, Collection
from datetime import datetime

from gi.repository import Adw, GObject, Gtk

from ..i18n import _

from .. import problem, rowmodel, system_updates, texts, updates, updates_text
from ..model import Entry
from .common import (boxed_list, clamp, label, logo, page_box, paragraph, scrolled, secondary, section, themed_image,
                     with_entry_source)
from .entry_actions import run_external
from .installed import COMPACT_WIDTH, ICON_SIZE, entry_icon
from .jobs import JobResult


def _wait_tooltip() -> str:
    return _("Wait until the current job is done")


def _button(text: str, style: str, name: str, on_clicked: Callable[[], None]) -> Gtk.Button:
    button = Gtk.Button(label=text, valign=Gtk.Align.CENTER)
    button.add_css_class(style)
    button.update_property([Gtk.AccessibleProperty.LABEL], [f"{text}, {name}" if name else text])
    button.connect("clicked", lambda _button: on_clicked())
    return button


class _Row(Gtk.ListBoxRow):
    """An icon, a name, one sentence and the buttons: at the right of the sentence, or under it on a narrow page."""

    def __init__(self, icon: Gtk.Widget, title: str, sentence: str, buttons: list[Gtk.Button], *,
                 compact: bool) -> None:
        super().__init__(activatable=False)
        self.buttons = buttons
        self.compact = compact
        self.add_css_class("app-row")
        self.box = Gtk.Box(spacing=12)
        icon.add_css_class("app-icon")
        self.box.append(icon)
        self.column = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2, valign=Gtk.Align.CENTER, hexpand=True)
        self.column.append(label(title, "row-title", lines=1))
        if sentence:
            self.column.append(secondary(sentence, lines=3))
        self.box.append(self.column)
        self.controls = Gtk.Box(spacing=8, valign=Gtk.Align.CENTER)
        for button in buttons:
            self.controls.append(button)
        self._place()
        self.set_child(self.box)
        self.update_property([Gtk.AccessibleProperty.LABEL], [f"{title}. {sentence}".strip()])

    def _place(self) -> None:
        parent = self.controls.get_parent()
        if parent is not None:
            parent.remove(self.controls)
        if not self.buttons:
            return
        if self.compact:
            self.controls.set_halign(Gtk.Align.START)
            self.controls.set_margin_top(6)
            self.column.append(self.controls)
        else:
            self.controls.set_halign(Gtk.Align.FILL)
            self.controls.set_margin_top(0)
            self.box.append(self.controls)

    def set_compact(self, compact: bool) -> None:
        if compact != self.compact:
            self.compact = compact
            self._place()


def _day_row(day: str, sentence: str) -> Gtk.ListBoxRow:
    box = Gtk.Box(spacing=12)
    when = label(day, "row-title", wrap=False)
    when.set_size_request(120, -1)
    when.set_valign(Gtk.Align.START)
    box.append(when)
    text = label(sentence)
    text.set_hexpand(True)
    box.append(text)
    row = Gtk.ListBoxRow(child=box, activatable=False)
    row.add_css_class("app-row")
    row.update_property([Gtk.AccessibleProperty.LABEL], [f"{day}. {sentence}"])
    return row


def _text_row(text: str) -> Gtk.ListBoxRow:
    row = Gtk.ListBoxRow(child=label(text), activatable=False)
    row.add_css_class("app-row")
    return row


def _with_button(box: Gtk.Box, button: Gtk.Button) -> Gtk.Box:
    """section()'s head has the title, then the hint at its right: the button goes last."""

    box.get_first_child().append(button)
    return box


class SystemUpdatesPage(Adw.NavigationPage):
    """The parts of the system with a newer version: name, the version now and the new one, an Update for each, and
    Update all. on_update(names): what to update."""

    def __init__(self, view: updates.UpdatesView, on_update: Callable[[list[str]], None], *,
                 blocked: Collection[str] = (), compact: bool = False,
                 background: system_updates.BackgroundUpdates = system_updates.BackgroundUpdates(),
                 installing: bool = False) -> None:
        super().__init__(title=_("System parts"), tag="system-updates")
        self._on_update = on_update
        # CaramOS' background system updates (system_updates.py): on, and installing right now.
        self.background, self.installing = background, installing
        self.view = view
        self.blocked = set(blocked)
        self.compact = compact
        self._busy = False
        self.buttons: list[Gtk.Button] = []
        self.rows: list[_Row] = []
        self.update_all_button: Gtk.Button | None = None
        self.body = Adw.Bin()
        header = Adw.HeaderBar()
        toolbar = Adw.ToolbarView(content=scrolled(clamp(self.body)))
        toolbar.add_top_bar(header)
        self.set_child(toolbar)
        self._draw()

    def update(self, view: updates.UpdatesView, blocked: Collection[str]) -> None:
        self.view, self.blocked = view, set(blocked)
        self._draw()

    def set_busy(self, busy: bool) -> None:
        self._busy = busy
        for button in self.buttons:
            self._sensitive(button)

    def set_compact(self, compact: bool) -> None:
        self.compact = compact
        for row in self.rows:
            row.set_compact(compact)

    def _sensitive(self, button: Gtk.Button) -> None:
        button.set_sensitive(not self._busy)
        button.set_tooltip_text(_wait_tooltip() if self._busy else None)

    def _draw(self) -> None:
        self.buttons, self.rows = [], []
        page = page_box()
        page.set_spacing(16)
        head = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        head.append(paragraph(secondary(updates_text.system_sentence(self.view))))
        if self.background.available:
            head.append(paragraph(secondary(updates_text.intro_sentence(self.background))))
        if self.installing:
            head.append(paragraph(secondary(updates_text.running_sentence())))
        page.append(head)
        listbox = boxed_list()
        names: list[str] = []
        for name, current, new in self.view.system:
            info = updates.UpdateInfo(current, new, 0, "apt")
            if name in self.blocked:
                row = _Row(themed_image("package-x-generic", size=ICON_SIZE), name,
                           updates_text.blocked_sentence(self.background), [], compact=self.compact)
            else:
                names.append(name)
                button = _button(_("Update"), "tinted", name, lambda name=name: self._on_update([name]))
                self.buttons.append(button)
                row = _Row(themed_image("package-x-generic", size=ICON_SIZE), name, updates_text.app_sentence(info),
                           [button], compact=self.compact)
            self.rows.append(row)
            listbox.append(row)
        title = _("System parts")
        block = section(title, listbox)
        if names:
            self.update_all_button = _button(_("Update all"), "suggested-action", "",
                                             lambda: self._on_update(list(names)))
            self.buttons.append(self.update_all_button)
            _with_button(block, self.update_all_button)
        else:
            self.update_all_button = None
        page.append(block)
        self.body.set_child(page)
        self.set_busy(self._busy)


class UpdatesPage(Adw.Bin):
    """store: the InventoryStore; jobs: the JobController (the window calls on_job_change when it changes).
    on_open_tool(tool): the CaramOS row ("update-center"). on_failure(action, name, steps, result, when): a job that did
    not work (the window shows its dialog and offers Ask for help). on_changed(): after a job changed the computer."""

    compact = GObject.Property(type=bool, default=False)

    def __init__(self, store, jobs, *, on_open_tool: Callable[[str], None],
                 on_failure: Callable[[str, str, list, JobResult, datetime], None] | None = None,
                 on_changed: Callable[[], None] | None = None) -> None:
        super().__init__()
        self.store = store
        self.jobs = jobs
        # CaramOS' background system updates, read at each drawing (system_updates.py; the tests give their own).
        self.background_state = system_updates.state
        self.background_running = system_updates.running
        self._on_open_tool = on_open_tool
        self._on_failure = on_failure
        self._on_changed = on_changed or (lambda: None)
        # Packages the helper left out because updating them would remove other software (until the next check).
        self.blocked: set[str] = set()
        self._busy = bool(jobs.busy)
        self._drawn: object = None
        self._toasted = ""
        self._buttons: list[Gtk.Button] = []
        self._rows: list[_Row] = []
        self.update_all_button: Gtk.Button | None = None
        self.system_page: SystemUpdatesPage | None = None
        self.error_toast: Adw.Toast | None = None

        self.check_button = Gtk.Button(label=_("Check again"), valign=Gtk.Align.CENTER)
        self.check_button.connect("clicked", lambda _button: self.check_again())
        self.spinner = Gtk.Spinner(visible=False)
        header = Adw.HeaderBar()
        header.pack_end(self.check_button)
        header.pack_end(self.spinner)

        loading = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=16, valign=Gtk.Align.CENTER)
        loading.append(Gtk.Spinner(spinning=True, width_request=32, height_request=32))
        loading.append(label(_("Looking for updates…"), "dim-label", xalign=0.5))
        self.problem = Adw.StatusPage(icon_name="dialog-warning-symbolic", title=_("The updates could not be looked up"),
                                      description=_error_sentence())
        retry = Gtk.Button(label=_("Try again"), halign=Gtk.Align.CENTER)
        retry.add_css_class("pill")
        retry.add_css_class("suggested-action")
        retry.connect("clicked", lambda _button: self.check_again())
        self.problem.set_child(retry)
        self.content = Adw.Bin()
        self.states = Gtk.Stack()
        self.states.add_named(loading, "loading")
        self.states.add_named(self.problem, "error")
        self.states.add_named(scrolled(clamp(self.content)), "page")
        self.state = "loading"

        self.toasts = Adw.ToastOverlay(child=self.states)
        toolbar = Adw.ToolbarView(content=self.toasts)
        toolbar.add_top_bar(header)
        self.root_page = Adw.NavigationPage(title=_("Updates"), tag="updates", child=toolbar)
        self.navigation = Adw.NavigationView()
        self.navigation.add(self.root_page)
        breakpoints = Adw.BreakpointBin(width_request=360, height_request=200, child=self.navigation)
        narrow = Adw.Breakpoint.new(Adw.BreakpointCondition.parse(f"max-width: {COMPACT_WIDTH}sp"))
        narrow.add_setter(self, "compact", True)
        breakpoints.add_breakpoint(narrow)
        self.set_child(breakpoints)
        self.connect("notify::compact", self._on_compact)

        store.subscribe(self._on_store)
        self._on_store()

    # Drawing -------------------------------------------------------------------------------

    def _on_compact(self, *_args) -> None:
        for row in self._rows:
            row.set_compact(self.compact)
        if self.system_page is not None:
            self.system_page.set_compact(self.compact)

    def _on_store(self) -> None:
        view = self.store.updates
        loading = self.store.loading
        self.spinner.set_visible(loading)
        self.spinner.set_spinning(loading)
        self.check_button.set_sensitive(not loading and not self._busy)
        if view is None:
            # No updates view: a scan that is running or has not run yet, else one that could not read the updates.
            failed = not loading and bool(self.store.error or self.store.inventory is not None)
            self.state = "error" if failed else "loading"
        else:
            self.state = "page"
            if view is not self._drawn:
                self._drawn = view
                self._draw(view)
                self._refresh_system_page(view)
        self.states.set_visible_child_name(self.state)
        self._announce_error()

    def _announce_error(self) -> None:
        """A check that failed while the list shows keeps the list and says so once, with a way to try again."""

        error = self.store.error
        if self.store.loading or not error:
            self._toasted = ""
        elif self.store.updates is not None and error != self._toasted:
            self._toasted = error
            self.error_toast = Adw.Toast(title=_error_sentence(), button_label=_("Try again"), timeout=0)
            self.error_toast.connect("button-clicked", lambda _toast: self.check_again())
            self.toasts.add_toast(self.error_toast)

    def _draw(self, view: updates.UpdatesView) -> None:
        self._buttons, self._rows = [], []
        self.update_all_button = None
        apt_updates = updates.upgrade_packages(view)
        page = page_box()
        background = self.background_state()
        head = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        head.append(paragraph(secondary(updates_text.intro_sentence(background))))
        if background.available and self.background_running():
            head.append(paragraph(secondary(updates_text.running_sentence())))
        checked = updates_text.checked_sentence(view.checked_at, datetime.now())
        if checked:
            head.append(paragraph(secondary(checked)))
        if view.online_failed:
            head.append(paragraph(secondary(updates_text.online_failed_sentence())))
        if updates.refresh_needed(view.apt_lists_age_hours):
            head.append(paragraph(secondary(updates_text.stale_sentence())))
        page.append(head)
        page.append(self._available(view, apt_updates, background))
        page.append(self._recent())
        self.content.set_child(page)
        self._set_busy_state()

    def _available(self, view: updates.UpdatesView, apt_updates: dict,
                   background: system_updates.BackgroundUpdates = system_updates.BackgroundUpdates()) -> Gtk.Widget:
        listbox = boxed_list()
        for entry, info in view.apps:
            blocked = updates_text.row_blocked(info, entry, apt_updates, self.blocked)
            buttons = [] if blocked else [self._track(_button(_("Update"), "tinted", entry.name,
                                                              lambda entry=entry: self.update_entry(entry)))]
            sentence = updates_text.blocked_sentence(background) if blocked else updates_text.app_sentence(info)
            self._add(listbox, _Row(entry_icon(entry), entry.name, with_entry_source(entry, sentence), buttons,
                                    compact=self.compact))
        if view.system:
            sentence = updates_text.system_sentence(view)
            icon = themed_image("package-x-generic", size=ICON_SIZE)
            view_button = _button(_("View"), "tinted", _("System parts"), self.open_system_page)
            self._add(listbox, _Row(icon, _("System parts"), sentence, [view_button], compact=self.compact))
        if view.caramos_update:
            icon = logo(ICON_SIZE)
            button = _button(_("Open the Update Center"), "tinted", "CaramOS",
                             lambda: self._on_open_tool("update-center"))
            self._add(listbox, _Row(icon, "CaramOS", updates_text.caramos_sentence(), [button],
                                    compact=self.compact))
        if listbox.get_first_child() is None:
            listbox.append(_text_row(updates_text.nothing_sentence(view.online_failed)))
        block = section(_("Updates available"), listbox)
        if rowmodel.updates_steps(view, skip=self.blocked) or rowmodel.user_flatpak_ids(view):
            self.update_all_button = self._track(_button(_("Update all"), "suggested-action", "", self.update_all))
            _with_button(block, self.update_all_button)
        if view.excluded:
            note = paragraph(secondary(updates_text.kernel_sentence(background)))
            note.set_margin_top(8)
            block.append(note)
        return block

    def _recent(self) -> Gtk.Widget:
        listbox = boxed_list()
        today = datetime.now().date()
        for group in self.store.history:
            sentence = updates_text.history_sentence(group)
            if sentence:
                listbox.append(_day_row(texts.day_text(group.day, today), sentence))
        if listbox.get_first_child() is None:
            listbox.append(_text_row(updates_text.empty_history_sentence()))
        return section(_("Updated recently"), listbox)

    def _track(self, button: Gtk.Button) -> Gtk.Button:
        self._buttons.append(button)
        return button

    def _add(self, listbox: Gtk.ListBox, row: _Row) -> None:
        self._rows.append(row)
        listbox.append(row)

    # The System parts page -----------------------------------------------------------------------

    def open_system_page(self) -> None:
        view = self.store.updates
        if view is None or not view.system:
            return
        background = self.background_state()
        page = SystemUpdatesPage(view, self.update_packages, blocked=self.blocked, compact=self.compact,
                                 background=background,
                                 installing=background.available and self.background_running())
        page.set_busy(self._busy)
        self.system_page = page
        page.connect("hidden", lambda _page: setattr(self, "system_page", None)
                     if self.system_page is page else None)
        self.navigation.push(page)

    def _refresh_system_page(self, view: updates.UpdatesView) -> None:
        page = self.system_page
        if page is None:
            return
        if view.system:
            page.update(view, self.blocked)
        else:
            self.navigation.pop()

    # Jobs ----------------------------------------------------------------------------------------

    def on_job_change(self) -> None:
        """The window tells the page that a job started or ended: while one runs, no Update button works."""

        busy = bool(self.jobs.busy)
        if busy != self._busy:
            self._busy = busy
            self._set_busy_state()
            self.check_button.set_sensitive(not busy and not self.store.loading)
            if self.system_page is not None:
                self.system_page.set_busy(busy)

    def _set_busy_state(self) -> None:
        for button in self._buttons:
            button.set_sensitive(not self._busy)
            button.set_tooltip_text(_wait_tooltip() if self._busy else None)

    def _toast(self, text: str) -> None:
        self.toasts.add_toast(Adw.Toast(title=text, timeout=6))

    def _is_busy(self) -> bool:
        if self.jobs.busy:
            self._toast(_wait_tooltip())
        return self.jobs.busy

    def update_all(self) -> None:
        view = self.store.updates
        self._update(view, rowmodel.updates_steps(view, skip=self.blocked), rowmodel.user_flatpak_ids(view),
                     _("Updating all"), "")

    def update_entry(self, entry: Entry) -> None:
        view = self.store.updates
        self._update(view, rowmodel.updates_steps(view, only=entry, skip=self.blocked),
                     rowmodel.user_flatpak_ids(view, only=entry), _("Updating %s") % entry.name, entry.name)

    def update_packages(self, names: list[str]) -> None:
        view = self.store.updates
        title = _("Updating %s") % names[0] if len(names) == 1 else _("Updating system parts")
        self._update(view, rowmodel.system_steps(view, names, self.blocked), [], title, names[0] if names else "")

    def _update(self, view, steps: list, flatpaks: list[str], title: str, name: str) -> None:
        """The helper's steps as one job (one password), then this account's own Flatpaks; one job at a time."""

        if self._is_busy():
            return
        if not steps and not flatpaks:
            # The newer version came meanwhile: the next scan shows the page as it is.
            self._toast(_("Nothing to update."))
            self._reload()
            return
        if steps:
            self.jobs.start(steps, title=title, entry_ids=(),
                            on_done=lambda result: self._helper_done(view, steps, flatpaks, title, name, result))
        else:
            self._user_flatpaks(view, steps, flatpaks, title, name, None)

    def _helper_done(self, view, steps, flatpaks, title: str, name: str, result: JobResult) -> None:
        self.blocked |= updates_text.blocked_packages(result)
        if result.cancelled or not flatpaks:
            self._finish(view, steps, name, result, None)
        else:
            self._user_flatpaks(view, steps, flatpaks, title, name, result)

    def _user_flatpaks(self, view, steps, flatpaks: list[str], title: str, name: str, first: JobResult | None) -> None:
        """This account's Flatpaks, one after the other, as a job without a password (useractions.flatpak_user)."""

        from .. import useractions

        def work() -> list[str]:
            return [app_id for app_id in flatpaks if not useractions.flatpak_user("update", app_id)]

        def make_result(failed, error: Exception | None) -> JobResult:
            failed = list(flatpaks) if error is not None else failed
            return JobResult(not failed, False, failed, {}, [f"flatpak --user update {app_id}: failed"
                                                             for app_id in failed])

        run_external(self.jobs, title, (), work, make_result,
                     lambda result: self._finish(view, steps + [("flatpak-user", flatpaks)], name, first, result))

    def _finish(self, view, steps, name: str, helper: JobResult | None, user: JobResult | None) -> None:
        """Every part of the job has ended: the page asks for a scan of this computer, and a toast says it worked, or a
        dialog says why it did not."""

        parts = [result for result in (helper, user) if result is not None]
        result = JobResult(all(part.ok for part in parts), any(part.cancelled for part in parts),
                           [item for part in parts for item in part.failed],
                           {key: code for part in parts for key, code in part.codes.items()},
                           [line for part in parts for line in part.logs],
                           {key: event for part in parts for key, event in part.events.items()})
        if not result.cancelled:
            record_update_logs(steps, result)
        # What the job updated leaves the page and the count now; the scan below says what is really left.
        ids, system = updates_text.updated_in_job(view, steps, result)
        if ids or system:
            self.store.drop_updates(ids, system=system)
        self._reload(rowmodel.updates_mode_after(steps, ok=result.ok and not result.cancelled))
        if (root := self.get_root()) is None or not root.get_visible():
            return   # closed meanwhile: the window's _finish_hidden_job says how it went
        self._on_changed()
        if result.cancelled:
            self._toast(_("Authentication was cancelled. Nothing was changed."))
        elif not result.ok:
            action, subject = updates_text.failed_subject(view, result)
            if name and action == "update":
                subject = subject or name
            if self._on_failure is not None:
                self._on_failure(action, subject, steps, result, datetime.now())
            else:
                self._toast(problem.failure_dialog_text(action, subject, result, False).heading)
        else:
            self._toast(_("Updated %s.") % name if name else _("Everything was updated."))

    def _reload(self, mode: str = "local") -> None:
        """A scan without the network (the lists on this computer), with the memory use if the last scan had it. After
        a job that updated a Flatpak app: with the network, so the app's row does not stay (rowmodel.updates_mode_after)."""

        inventory = self.store.inventory
        ram = inventory is not None and any(entry.ram_bytes is not None for entry in inventory.entries)
        self.store.load(ram=ram, updates=mode)

    # Check again ---------------------------------------------------------------------------------

    def check_again(self) -> None:
        """Flatpak, Zalo and the lists on this computer, without a password. When the software list is more than a day
        old, it is refreshed first (apt-refresh, with the password, spec 7.5)."""

        if self._is_busy() or self.store.loading:
            return
        self.blocked.clear()
        view = self.store.updates
        if view is not None and updates.refresh_needed(view.apt_lists_age_hours):
            self.jobs.start([("apt-refresh", [])], title=_("Refreshing the software list"), entry_ids=(),
                            on_done=self._refreshed)
        else:
            self.store.load(updates="network")

    def _refreshed(self, result: JobResult) -> None:
        if (root := self.get_root()) is None or not root.get_visible():
            return
        if result.cancelled:
            self._toast(_("Authentication was cancelled. Nothing was changed."))
            return
        if not result.ok:
            event = next((result.events[item] for item in result.failed if item in result.events), {})
            self._toast(problem.explained_text(event) or _("The software list could not be refreshed."))
        self.store.load(updates="network")


def _error_sentence() -> str:
    return _("Something went wrong while looking for updates. Try again.")


KEEP_EACH = 20   # an update of more things than this keeps the log only for the ones that failed


def record_update_logs(steps, result: JobResult) -> None:
    """Report this app (app_logs.py): the job's log kept for each package or Flatpak it updated, so a report about one
    of them carries it. A big update keeps it only for those that failed, not a copy per package."""

    from .. import app_logs

    items = list(dict.fromkeys(item for _verb, ids in steps for item in ids))
    failed = set(result.failed)
    for item in items:
        if item in failed or len(items) <= KEEP_EACH:
            app_logs.record((item,), "update", result.logs, ok=item not in failed)
