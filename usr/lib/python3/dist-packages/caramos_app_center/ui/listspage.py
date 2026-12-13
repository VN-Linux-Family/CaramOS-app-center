"""Back up apps: save the apps of this computer to a file, or install the apps of a file saved here or on another
computer. The work is the window's (applist_actions.py, the win.export-list and win.import-list actions); this page
says what each one does and, plainly, what the file holds and what it does not (the owner asked for it on 11/12:
people must not think their documents are kept). Before 2026-12-11 the two were items of the sidebar's menu; until the
evening of 11/12 the page was "App lists". Since 12/12 (owner) the same list can also be kept in the member's account on
the apps site (Back up to your account), and installed from there on another computer.
"""

from __future__ import annotations

import datetime
from collections.abc import Callable

from gi.repository import Adw, GLib, Gtk

from .. import account, auto_backup
from ..account import Backup
from ..i18n import _, ngettext
from .account import AccountState, ask_sign_in, error_text
from .common import boxed_list, clamp, page_box, scrolled, secondary, section, section_title


def when_text(created: str) -> str:
    """The site's time (UTC, "YYYY-MM-DD HH:MM:SS") in this computer's time, as "12/12/2026 09:34"."""

    try:
        moment = datetime.datetime.strptime(created, "%Y-%m-%d %H:%M:%S").replace(tzinfo=datetime.timezone.utc)
    except ValueError:
        return created
    return moment.astimezone().strftime("%d/%m/%Y %H:%M")


def short_when(created: str, now: datetime.datetime | None = None) -> str:
    """The site's time in this computer's time, short: "13/12 14:05", "14:05 today", the year only when it is not
    this one."""

    try:
        moment = datetime.datetime.strptime(created, "%Y-%m-%d %H:%M:%S").replace(tzinfo=datetime.timezone.utc)
    except ValueError:
        return created
    moment = moment.astimezone()
    now = (now or datetime.datetime.now().astimezone()).astimezone(moment.tzinfo)
    clock = moment.strftime("%H:%M")
    if moment.date() == now.date():
        return _("%s today") % clock
    return moment.strftime("%d/%m " if moment.year == now.year else "%d/%m/%Y ") + clock


def backup_title(backup: Backup, now: datetime.datetime | None = None) -> str:
    """The computer's name, its edition and when: computers made from one disk image (a school lab) all have the same
    name, so the name alone does not tell their backups apart (owner check 13/12: every row said "caramos-disk")."""

    edition = {"cinnamon": "Cinnamon", "xfce": "Xfce"}.get(backup.edition, "")
    parts = [backup.label or _("A computer"), edition, short_when(backup.created, now) if backup.created else ""]
    return ", ".join(part for part in parts if part)   # DESIGN.md: words with commas, never joined with "·"


def backup_about(backup: Backup, here: str = "") -> str:
    """here: this computer's device_id; its own backups say so."""

    parts = [_("The computer you are using") if here and backup.device == here else "",
             _("Automatic") if backup.auto else "",
             ngettext("%d app", "%d apps", backup.app_count) % backup.app_count,
             f"CaramOS {backup.caramos}" if backup.caramos else ""]
    return ", ".join(part for part in parts if part)


def _fact(title: str, about: str) -> Adw.ActionRow:
    """A line of "What the backup holds" or "Not in the backup": the two lists say it in words (owner check 13/12:
    not with ticks and crosses)."""

    return Adw.ActionRow(title=GLib.markup_escape_text(title), subtitle=GLib.markup_escape_text(about),
                         subtitle_lines=3)


def _row(title: str, about: str, verb: str, action: str, icon: str) -> Adw.ActionRow:
    """action: the window's action the button runs, or "" for a button the caller connects."""

    row = Adw.ActionRow(title=GLib.markup_escape_text(title), subtitle=GLib.markup_escape_text(about),
                        subtitle_lines=3)
    row.add_prefix(Gtk.Image(icon_name=icon, pixel_size=24, valign=Gtk.Align.CENTER))
    button = Gtk.Button(label=verb, valign=Gtk.Align.CENTER)
    if action:
        button.set_action_name(action)
    row.add_suffix(button)
    row.set_activatable_widget(button)
    return row


class ListsView(Gtk.Box):
    def __init__(self, *, account_state: AccountState | None = None,
                 on_back_up: Callable[[Callable[[], None]], None] | None = None,
                 on_install: Callable[[str, bool], None] | None = None,
                 on_auto: Callable[[bool], None] | None = None) -> None:
        """account_state: the window's account; on_back_up(done): back up to the account, then done(); on_install(text,
        this_computer): install from a backup of the account (the text of its file; whether the computer in use saved
        it); on_auto(on): the Back up automatically switch was
        turned. Without them, the page has no account part."""

        super().__init__(orientation=Gtk.Orientation.VERTICAL)
        self.account_state = account_state
        self.on_back_up = on_back_up
        self.on_install = on_install
        self.on_auto = on_auto
        self.backups: list[Backup] | None = None
        self.backups_error: Exception | None = None
        self.loading = False
        self.saving = False
        listbox = boxed_list()
        listbox.append(_row(_("Back up your apps"),
                            _("Saves the names of the apps you installed in one small file."), _("Save…"),
                            "win.export-list", "document-save-symbolic"))
        listbox.append(_row(_("Install from a backup"),
                            _("Open a backup made here or on another CaramOS computer, choose the apps, and install "
                              "them at once."), _("Open…"), "win.import-list", "document-open-symbolic"))
        page = page_box()
        page.append(section(_("Back up and install again"), listbox,
                            description=_("Handy after installing CaramOS again, for a new computer, or for every "
                                          "computer of a school lab.")))
        self.account_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        if account_state is not None:
            page.append(self.account_box)
            account_state.connect(lambda _account: self._account_changed())
        facts = boxed_list()
        facts.append(_fact(_("Apps you installed from the App Center"), _("Zalo, WPS Office, Google Chrome and the "
                                                                          "others you chose.")))
        facts.append(_fact(_("Apps you installed from Flathub"), _("Installed again from Flathub.")))
        facts.append(_fact(_("Apps you installed from the Ubuntu archive"), _("GParted and the others you added.")))
        page.append(section(_("What the backup holds"), facts,
                            description=_("Only the names of the apps: the file is a few kilobytes.")))
        left_out = boxed_list()
        left_out.append(_fact(_("Your files and the apps' data"),
                              _("Documents, pictures, chats, settings and passwords. Copy your home folder to a USB "
                                "drive to keep them.")))
        left_out.append(_fact(_("Apps that come with CaramOS"),
                              _("Firefox, Files, Notes and the other apps every CaramOS computer has already.")))
        page.append(section(_("Not in the backup"), left_out))
        view = Adw.ToolbarView(content=scrolled(clamp(page)))
        view.add_top_bar(Adw.HeaderBar())
        self.append(view)

    # The account ------------------------------------------------------------------------------

    def refresh(self) -> None:
        """Each time the section opens: the account's backups."""

        if self.account_state is None:
            return
        self._load()

    def _account_changed(self) -> None:
        self.backups, self.backups_error = None, None
        self._load()

    def _load(self) -> None:
        state = self.account_state
        if state.account is None or self.loading:
            self._draw()
            return
        self.loading = True
        self._draw()

        def done(backups, error) -> None:
            self.loading = False
            self.backups_error = error
            if error is None:
                self.backups = backups
            self._draw()

        state.run(lambda member: account.backups(member, http=state.http), done)

    def _back_up(self) -> None:
        if self.saving or self.on_back_up is None:
            return
        self.saving = True
        self._draw()

        def done() -> None:
            self.saving = False
            self.backups = None
            self._load()

        self.on_back_up(done)

    def _install(self, backup: Backup) -> None:
        state = self.account_state

        def done(text, error) -> None:
            if error is not None:
                self.backups_error = error
                self._draw()
            elif self.on_install is not None:
                here = auto_backup.device_id()
                self.on_install(text, bool(backup.device) and backup.device == here)

        state.run(lambda member: account.backup_text(member, backup.id, http=state.http), done)

    def _delete(self, backup: Backup) -> None:
        dialog = Adw.AlertDialog(heading=_("Delete this backup?"),
                                 body=_("The backup of %(name)s from %(when)s leaves your account. The apps on this "
                                        "computer stay.") % {"name": backup.label or _("a computer"),
                                                             "when": when_text(backup.created)})
        dialog.add_response("cancel", _("Cancel"))
        dialog.add_response("delete", _("Delete"))
        dialog.set_response_appearance("delete", Adw.ResponseAppearance.DESTRUCTIVE)
        dialog.set_default_response("cancel")
        dialog.connect("response", lambda _dialog, answer: answer == "delete" and self._really_delete(backup))
        dialog.present(self)

    def _really_delete(self, backup: Backup) -> None:
        state = self.account_state

        def done(_result, error) -> None:
            self.backups_error = error
            self.backups = None
            self._load()

        state.run(lambda member: account.delete_backup(member, backup.id, http=state.http), done)

    def _draw(self) -> None:
        while (child := self.account_box.get_first_child()) is not None:
            self.account_box.remove(child)
        state = self.account_state
        listbox = boxed_list()
        if state.account is None:
            description = _("Sign in with your VNLF account to keep the backup there: on another computer, sign in and "
                            "install the same apps, no file to carry.")
            sign_in = Gtk.Button(label=_("Sign in"), halign=Gtk.Align.START, margin_top=8)
            sign_in.add_css_class("suggested-action")
            sign_in.connect("clicked", lambda _button: ask_sign_in(self, state))
            group = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
            group.append(section_title(_("Back up to your account")))
            text = secondary(description)
            text.set_margin_top(2)
            group.append(text)
            group.append(sign_in)
            self.account_box.append(group)
            return
        name = account.computer_name()
        save = _row(_("Back up to your account"),
                    _("Saves the apps of this computer (%s) in your account. Only you can see it.") % name if name
                    else _("Saves the apps of this computer in your account. Only you can see it."),
                    _("Backing up…") if self.saving else _("Back up"), "", "folder-remote-symbolic")
        button = save.get_activatable_widget()
        button.set_sensitive(not self.saving)
        button.connect("clicked", lambda _button: self._back_up())
        listbox.append(save)
        if self.on_auto is not None:
            auto = Adw.SwitchRow(title=_("Back up automatically"),
                                 subtitle=_("Each time the apps of this computer change, the App Center saves the list "
                                            "again. The account keeps one automatic backup per computer: the new one "
                                            "replaces the old."))
            auto.set_subtitle_lines(3)
            auto.set_active(auto_backup.is_on(auto_backup.load(), state.account))
            auto.connect("notify::active", lambda row, _spec: self.on_auto(row.get_active()))
            self.auto_row = auto
            listbox.append(auto)
        here = auto_backup.device_id() if self.backups else ""
        for backup in self.backups or []:
            listbox.append(self._backup_row(backup, here))
        if self.loading and self.backups is None:
            description = _("Asking the apps site…")
        elif self.backups_error is not None:
            description = error_text(self.backups_error)
        elif not self.backups:
            description = _("No backup in the account %s yet.") % state.account.email
        else:
            description = _("The backups of the account %s, newest first. The account keeps the last 10.") % \
                state.account.email
        self.account_box.append(section(_("In your account"), listbox, description=description))

    def _backup_row(self, backup: Backup, here: str = "") -> Adw.ActionRow:
        row = Adw.ActionRow(title=GLib.markup_escape_text(backup_title(backup)),
                            subtitle=GLib.markup_escape_text(backup_about(backup, here)), subtitle_lines=2)
        row.add_prefix(Gtk.Image(icon_name="emblem-synchronizing-symbolic" if backup.auto else "computer-symbolic",
                                 pixel_size=24, valign=Gtk.Align.CENTER))
        install = Gtk.Button(label=_("Install…"), valign=Gtk.Align.CENTER)
        install.set_tooltip_text(_("Choose apps of this backup and install them"))
        install.connect("clicked", lambda _button, b=backup: self._install(b))
        row.add_suffix(install)
        delete = Gtk.Button(icon_name="user-trash-symbolic", valign=Gtk.Align.CENTER, tooltip_text=_("Delete"))
        delete.add_css_class("flat")
        delete.connect("clicked", lambda _button, b=backup: self._delete(b))
        row.add_suffix(delete)
        return row
