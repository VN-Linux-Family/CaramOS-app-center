"""Cleanup: what can go to give disk space back (cleanup.py measures it). The account's own things go without a
password: the Trash is emptied, thumbnails are deleted (made again when needed), the data of Flatpak apps that were
removed goes to the Trash. Packages nothing needs, downloaded package files and Flatpak runtimes nothing uses go
through the helper (pkg-remove, apt-clean, flatpak-unused), with the password.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from pathlib import Path

from gi.repository import Adw, GLib, Gtk

from .. import cleanup, texts
from ..cleanup import Cleanup, Leftover
from ..i18n import _, ngettext
from .common import background, boxed_list, clamp, label, page_box, paragraph, scrolled, secondary, section

# run_job(steps, title, on_done(ok)): the window's JobController with the password, as Updates runs it.
RunJob = Callable[[list[tuple[str, list[str]]], str, Callable[[bool], None]], bool]


def _button(text: str, on_clicked: Callable[[], None], sensitive: bool = True) -> Gtk.Button:
    button = Gtk.Button(label=text, valign=Gtk.Align.CENTER, sensitive=sensitive)
    button.connect("clicked", lambda _button: on_clicked())
    return button


class CleanupView(Gtk.Box):
    def __init__(self, *, run_job: RunJob, on_toast: Callable[[str], None], home: Path | None = None,
                 measure: Callable[[], Cleanup] | None = None, names: Mapping[str, str] | None = None) -> None:
        """names: the catalog's apps by Flatpak id, the names of left data (cleanup.leftover_name)."""

        super().__init__(orientation=Gtk.Orientation.VERTICAL)
        self.home = home or Path.home()
        self.names = names or {}
        self.run_job, self.on_toast = run_job, on_toast
        self._measure = measure or (lambda: cleanup.measure(self.home, _run))
        self.found: Cleanup | None = None
        self.measuring = False
        # Something was cleaned while a measure ran: that measure is from before it, so one more follows.
        self._measure_again = False

        again = Gtk.Button(icon_name="view-refresh-symbolic", tooltip_text=_("Measure again"))
        again.update_property([Gtk.AccessibleProperty.LABEL], [_("Measure again")])
        again.connect("clicked", lambda _button: self.refresh())
        header = Adw.HeaderBar()
        header.pack_start(again)
        self.body = Adw.Bin(vexpand=True)
        view = Adw.ToolbarView(content=self.body)
        view.add_top_bar(header)
        self.append(view)
        self.refresh()

    # Measuring -----------------------------------------------------------------------------

    def refresh(self, cleaned: bool = False) -> None:
        """cleaned: something was just cleaned, so the sizes shown are old: the page waits, greyed, for the new ones
        (they took 10 to 20 s, while Remove still asked to remove what was gone)."""

        if cleaned and self.found is not None:
            self.body.set_sensitive(False)
        if self.measuring:
            self._measure_again = self._measure_again or cleaned
            return
        self.measuring = True
        if self.found is None:
            spinner = Gtk.Spinner(spinning=True, width_request=32, height_request=32)
            self.body.set_child(Adw.StatusPage(title=_("Measuring what can go…"), child=spinner))
        background(self._measure, self._measured)

    def _measured(self, found: Cleanup | None, error: Exception | None) -> None:
        self.measuring = False
        self.found = found if error is None else (self.found or Cleanup())
        if self._measure_again:
            self._measure_again = False
            self.refresh()
            return
        self._draw()
        self.body.set_sensitive(True)

    # Drawing -------------------------------------------------------------------------------

    def _draw(self) -> None:
        found = self.found or Cleanup()
        page = page_box()
        total = label(_("About %s can be freed") % texts.amount_text(found.total) if found.total else
                      _("Nothing to clean up"), "page-title")
        page.append(total)
        page.append(paragraph(secondary(_("None of this touches your documents or the apps you use."))))

        listbox = boxed_list()
        listbox.append(self._trash_row(found))
        listbox.append(self._row(_("Thumbnails"), _("Small pictures of your files; they are made again when a folder "
                                                    "is opened."), found.thumbnails_bytes,
                                 _("Delete"), self.clear_thumbnails))
        listbox.append(self._autoremove_row(found))
        if found.runtimes:
            listbox.append(self._runtimes_row(found))
        listbox.append(self._row(_("Downloaded install files"),
                                 _("Kept after each install and update; not needed any more."), found.apt_cache_bytes,
                                 _("Delete"), self.clean_apt_cache))
        page.append(section(_("Space that can be freed"), listbox))

        if found.leftovers:
            leftovers = boxed_list()
            for leftover in found.leftovers:
                leftovers.append(self._leftover_row(leftover))
            page.append(section(_("Data of removed apps"), leftovers,
                                description=_("Settings and files of Flatpak apps that are no longer installed. In "
                                              "the Trash they can still be brought back.")))
        self.body.set_child(scrolled(clamp(page)))

    def _row(self, title: str, about: str, size: int, verb: str, action: Callable[[], None]) -> Adw.ActionRow:
        row = Adw.ActionRow(title=GLib.markup_escape_text(title), subtitle=GLib.markup_escape_text(about),
                            subtitle_lines=2)
        row.add_suffix(self._size(size))
        row.add_suffix(_button(verb, action, sensitive=size > 0))
        return row

    @staticmethod
    def _size(size: int) -> Gtk.Label:
        return secondary(texts.amount_text(size) if size else _("Nothing in it"), wrap=False)

    def _trash_row(self, found: Cleanup) -> Adw.ActionRow:
        about = ngettext("%d item", "%d items", found.trash_items) % found.trash_items if found.trash_items else \
            _("Files you deleted stay here until it is emptied.")
        return self._row(_("Trash"), about, found.trash_bytes, _("Empty"), self.ask_empty_trash)

    def _autoremove_row(self, found: Cleanup) -> Gtk.Widget:
        count = len(found.autoremove)
        about = _("Old Linux kernels and the libraries of removed apps.")
        if not count:
            return self._row(_("Parts nothing uses any more"), about, 0, _("Remove"), self.ask_autoremove)
        row = Adw.ExpanderRow(title=GLib.markup_escape_text(_("Parts nothing uses any more")),
                              subtitle=GLib.markup_escape_text(
                                  (ngettext("%d part", "%d parts", count) % count) + ". " + about))
        # An expander row puts each suffix before the ones added earlier: the button first, so the size reads first.
        row.add_suffix(_button(_("Remove"), self.ask_autoremove))
        row.add_suffix(self._size(found.autoremove_bytes))
        for name, size in found.autoremove:
            inner = Adw.ActionRow(title=GLib.markup_escape_text(name))
            inner.add_suffix(secondary(texts.amount_text(size), wrap=False))   # an installed part is never "empty"
            row.add_row(inner)
        return row

    def _runtimes_row(self, found: Cleanup) -> Gtk.Widget:
        """Flatpak runtimes nothing uses: listed only when there are some (most computers have no Flathub app)."""

        count = len(found.runtimes)
        about = _("Flathub apps need them to run; the apps that used these were removed or moved to newer ones.")
        row = Adw.ExpanderRow(title=GLib.markup_escape_text(_("Flathub parts nothing uses any more")),
                              subtitle=GLib.markup_escape_text(
                                  (ngettext("%d part", "%d parts", count) % count) + ". " + about))
        row.add_suffix(_button(_("Remove"), self.ask_remove_runtimes))
        row.add_suffix(self._size(found.runtimes_bytes))
        for ref, size in found.runtimes:
            inner = Adw.ActionRow(title=GLib.markup_escape_text(cleanup.runtime_name(ref)))
            inner.add_suffix(secondary(texts.amount_text(size), wrap=False))
            row.add_row(inner)
        return row

    def _leftover_row(self, leftover: Leftover) -> Adw.ActionRow:
        name = cleanup.leftover_name(leftover.app_id, self.names)
        row = Adw.ActionRow(title=GLib.markup_escape_text(name), subtitle=GLib.markup_escape_text(leftover.app_id))
        row.add_suffix(self._size(leftover.size))
        row.add_suffix(_button(_("Move to Trash"), lambda leftover=leftover: self.trash_leftover(leftover)))
        return row

    # What the person does ------------------------------------------------------------------

    def _ask(self, heading: str, body: str, verb: str, then: Callable[[], None]) -> None:
        dialog = Adw.AlertDialog(heading=heading, body=body)
        dialog.add_response("cancel", _("Cancel"))
        dialog.add_response("go", verb)
        dialog.set_response_appearance("go", Adw.ResponseAppearance.DESTRUCTIVE)
        dialog.set_default_response("cancel")
        dialog.set_close_response("cancel")
        dialog.connect("response", lambda _dialog, response: response == "go" and then())
        dialog.present(self.get_root())

    def _own(self, work: Callable[[], None], done_text: str, failed_text: str) -> None:
        """The account's own cleaning, in a thread; measured again after."""

        def finished(_result, error: Exception | None) -> None:
            self.on_toast(failed_text if error is not None else done_text)
            self.refresh(cleaned=True)

        background(work, finished)

    def ask_empty_trash(self) -> None:
        items = self.found.trash_items if self.found else 0
        self._ask(_("Empty the Trash?"),
                  ngettext("%d item is deleted for good; it cannot be brought back.",
                           "%d items are deleted for good; they cannot be brought back.", items) % items,
                  _("Empty"), self.empty_trash)

    def empty_trash(self) -> None:
        self._own(cleanup.empty_trash, _("The Trash is empty."), _("The Trash could not be emptied."))

    def clear_thumbnails(self) -> None:
        self._own(lambda: cleanup.clear_thumbnails(self.home), _("Thumbnails deleted."),
                  _("The thumbnails could not be deleted."))

    def trash_leftover(self, leftover: Leftover) -> None:
        name = cleanup.leftover_name(leftover.app_id, self.names)
        self._own(lambda: cleanup.trash_leftover(leftover, self.home), _("The data of %s is in the Trash.") % name,
                  _("The data of %s could not be moved.") % name)

    def ask_autoremove(self) -> None:
        names = [name for name, _size in (self.found.autoremove if self.found else [])]
        if not names:
            return
        self._ask(ngettext("Remove %d part nothing uses?", "Remove %d parts nothing uses?", len(names))
                  % len(names),
                  _("Old Linux kernels and libraries that removed apps left behind. The kernel in use and the apps "
                    "you have stay."), _("Remove"),
                  lambda: self._remove_parts(names))

    def _remove_parts(self, names: list[str]) -> None:
        """Only while the page still shows these: a dialog left open over a page measured again asks nothing."""

        if self.found is None or [name for name, _size in self.found.autoremove] != names:
            return
        self._helper([("pkg-remove", names)], _("Removing parts nothing uses"))

    def ask_remove_runtimes(self) -> None:
        refs = [ref for ref, _size in (self.found.runtimes if self.found else [])]
        if not refs:
            return
        self._ask(ngettext("Remove %d Flathub part no app uses any more?",
                           "Remove %d Flathub parts no app uses any more?", len(refs)) % len(refs),
                  _("No app on this computer needs them now. A Flathub app that needs one again downloads it again."),
                  _("Remove"), lambda: self._remove_runtimes(refs))

    def _remove_runtimes(self, refs: list[str]) -> None:
        """Only while the page still shows these, as _remove_parts."""

        if self.found is None or [ref for ref, _size in self.found.runtimes] != refs:
            return
        self._helper([("flatpak-unused", refs)], _("Removing Flathub parts nothing uses"))

    def clean_apt_cache(self) -> None:
        self._helper([("apt-clean", [])], _("Deleting downloaded install files"))

    def _helper(self, steps: list[tuple[str, list[str]]], title: str) -> None:
        def done(ok: bool) -> None:
            self.on_toast(_("Done.") if ok else _("Not everything could be cleaned up."))
            self.refresh(cleaned=True)

        if not self.run_job(steps, title, done):
            self.on_toast(_("Wait until the App Center finishes what it is doing."))


def _run(args: list[str]) -> str:
    """Stdout whatever the exit code: dpkg-query exits 1 when one of the names is gone already."""

    from ..pkgdb import run_any

    return run_any(args)
