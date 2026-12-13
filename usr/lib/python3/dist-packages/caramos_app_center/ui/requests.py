"""Ask for an app (owner 2026-12-11): the form that sends a request to the VNLF apps site, and this computer's requests
with what became of each one: being looked for, found (with Install), no Linux version yet. Below them, Help others
find (owner 2026-12-12): the apps other CaramOS users are looking for, each with a Suggest button. Signed in with the
VNLF account (ui/account.py), Suggest picks one of the site's apps right here; without an AccountState it opens
the site's Community help page. Signed in, the requests follow the account (owner 2026-12-12): sent with its token, and
the list brings the ones asked on the person's other computers; signing in asks the site again, signing out takes the
account's off the list. The work without GTK is in app_requests.py. Find apps opens this section, with the words typed
there, when a search finds nothing.

The reports sent with Report this app (owner 2026-12-12, ui/report.py) are listed here too, with the CaramOS team's
status and reply: this section is the one place where the person hears back. They follow the account the same way
(app_reports.py).
"""

from __future__ import annotations

import datetime
import time
from collections.abc import Callable

from gi.repository import Adw, GLib, Gtk

from .. import account, app_reports, app_requests
from ..account import Account, AccountError
from ..app_reports import ReportStatus, ReportStore
from ..app_requests import AppRequest, Checked, OpenRequest, RequestError, Store
from ..i18n import _, ngettext
from .account import AccountState, ask_sign_in, error_text as account_error_text, locale
from .common import Preedit, background, boxed_list, clamp, label, open_uri, page_box, scrolled, secondary, section, themed_image
from .detail import display_url

OTHERS_EVERY = 5 * 60   # seconds before the section asks the site again for the apps others look for


def state_text(request: AppRequest) -> str:
    return {"searching": _("Being looked for"), "found": _("Found"), "no_linux": _("No Linux version yet"),
            "closed": _("Closed")}[request.state]


def _date(when: float) -> str:
    return datetime.datetime.fromtimestamp(when).strftime("%d/%m/%Y") if when > 0 else ""


def sentences(parts: list[str]) -> str:
    """A row's facts as sentences (DESIGN.md: never joined with "·"): "Does not install. Sent on 13/12/2026".
    A part that ends a sentence itself (a note typed with its full stop) gets no second one."""

    text = ""
    for part in (p.strip() for p in parts):
        if not part:
            continue
        if text:
            text += " " if text.endswith((".", "!", "?", "…", ":")) else ". "
        text += part
    return text


def error_text(error: Exception, *, asking: bool = False) -> str:
    """Why sending failed, or (asking) why the answers could not be read."""

    kind = error.kind if isinstance(error, RequestError) else "refused"
    if kind == "network":
        return _("Could not reach the apps site. Check the Internet connection and try again.")
    if asking:
        return _("Could not read the answers from the apps site. Try again later.")
    if kind == "rate-limited":
        return _("This computer asked many times today. Try again tomorrow.")
    return _("The apps site did not take the request. Try again later.")


class RequestsView(Gtk.Box):
    def __init__(self, *, on_install: Callable[[str], None], on_seen: Callable[[int], None],
                 store: Store | None = None, send=app_requests.send, check=app_requests.check,
                 open_requests=app_requests.open_requests, account_state: AccountState | None = None,
                 search_apps: Callable[[str], list] | None = None, on_toast: Callable[[str], None] | None = None,
                 reports: ReportStore | None = None, reports_mine=app_reports.mine,
                 add_toast: Callable[[Adw.Toast], None] | None = None,
                 opener: Callable[[str], Callable[[], None] | None] | None = None) -> None:
        """on_install(link): open an install link (caramos-app://install/<id>) in the App Center. on_seen(n): the number
        of answers not seen yet, requests' and reports', for the sidebar (0 once this section showed them).
        reports_mine(device, token=, account=): the site's answers to the reports (app_reports.mine).
        add_toast(toast): the window's toasts, for the Undo of a removed request. opener(install id): what opens the
        found app when it is installed already (its row shows Open, not Install), None when it is not."""

        super().__init__(orientation=Gtk.Orientation.VERTICAL)
        self.on_install = on_install
        self.opener = opener or (lambda _install_id: None)
        self.on_seen = on_seen
        self.store = store or Store.load()
        self._send = send
        self._check = check
        self._open_requests = open_requests
        self.account_state = account_state
        self.search_apps = search_apps
        self.on_toast = on_toast or (lambda _text: None)
        self.add_toast = add_toast or (lambda _toast: None)
        # Takes requests off the account (a thread): the ids it took off.
        self._forget = lambda ids, token: app_requests.forget_all(ids, token=token)
        self.sending = False
        self.checking = False
        self.again = False      # the account changed while the site was being asked: ask again after
        self.check_error: Exception | None = None
        self.others: list[OpenRequest] | None = None
        self.others_error: Exception | None = None
        self.others_at = 0.0
        self.loading_others = False
        self.reports = reports or ReportStore.load()
        self._reports_mine = reports_mine
        self.checking_reports = False
        self.reports_again = False
        self.reports_error: Exception | None = None

        self.name = Adw.EntryRow(title=_("App name"))
        self.name.connect("changed", lambda *_args: self._update_button())
        self.name.connect("entry-activated", lambda *_args: self._send_clicked())
        self.note = Adw.EntryRow(title=_("Note (optional): what you use it for, its Windows name…"))
        self.note.connect("entry-activated", lambda *_args: self._send_clicked())
        form = boxed_list()
        form.append(self.name)
        form.append(self.note)
        self.button = Gtk.Button(label=_("Send"), halign=Gtk.Align.START, margin_top=12)
        self.button.add_css_class("suggested-action")
        self.button.connect("clicked", lambda _button: self._send_clicked())
        self.sent_error = secondary("")
        self.sent_error.add_css_class("error")
        self.sent_error.set_visible(False)
        ask = section(_("Ask for an app"), form,
                      description=_("Can't find an app you need? Send its name: the Vietnam Linux Family looks for a "
                                    "version that runs on CaramOS, and the App Center tells you the answer here."))
        self.privacy = secondary("")
        self.privacy.set_margin_top(8)
        ask.append(self.privacy)
        ask.append(self.button)
        ask.append(self.sent_error)

        self.list_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        self.reports_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        self.others_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        page = page_box()
        page.append(ask)
        page.append(self.list_box)
        page.append(self.reports_box)
        page.append(self.others_box)
        view = Adw.ToolbarView(content=scrolled(clamp(page)))
        view.add_top_bar(Adw.HeaderBar())
        self.append(view)
        self._update_button()
        self.account_email = self._email()     # the account the list is for ("" signed out)
        self.store.keep_account(self.account_email)
        self.reports.keep_account(self.account_email)
        self._draw_privacy()
        self._draw()
        self._draw_reports()
        self._draw_others()
        if account_state is not None:
            account_state.connect(self._account_changed)

    # The account -----------------------------------------------------------------------------

    def _member(self) -> Account | None:
        return self.account_state.account if self.account_state is not None else None

    def _email(self) -> str:
        member = self._member()
        return member.email if member is not None else ""

    def _account_changed(self, _member: Account | None) -> None:
        """Signed in: ask the site for the account's requests. Signed out (or another account): its requests leave the
        list. Seen only when the section is on the screen; otherwise the sidebar counts the new answers."""

        if self.store.keep_account(self._email()):
            self._save()
        if self.reports.keep_account(self._email()):
            self._save_reports()
        self._draw_privacy()
        self._draw()
        self._draw_reports()
        self._draw_others()
        if self._email() == self.account_email:
            return     # the same account (new tokens, a confirmed email): nothing to ask
        self.account_email = self._email()
        if self.checking:
            self.again = True
        else:
            self.refresh(seen=self.get_mapped())
        if self.checking_reports:
            self.reports_again = True

    def _draw_privacy(self) -> None:
        if self._member() is None:
            self.privacy.set_label(_("Sends only the name and the note you type: nothing about you or this computer."))
        else:
            self.privacy.set_label(_("Sends the name and the note you type, and keeps the request in your VNLF account: "
                                     "your other computers signed in to it show it too."))

    # The form --------------------------------------------------------------------------------

    def ask(self, name: str) -> None:
        """Fill in the name (from Find apps) and put the cursor in the note."""

        self.name.set_text(app_requests.clean_name(name))
        self.sent_error.set_visible(False)
        GLib.idle_add(lambda: self.note.grab_focus() and False)

    def _update_button(self) -> None:
        self.button.set_label(_("Sending…") if self.sending else _("Send"))
        self.button.set_sensitive(not self.sending and app_requests.name_ok(self.name.get_text()))

    def _send_clicked(self) -> None:
        if self.sending or not app_requests.name_ok(self.name.get_text()):
            return
        name, note = self.name.get_text(), self.note.get_text()
        self.sending = True
        self.sent_error.set_visible(False)
        self._update_button()

        def done(request, error) -> None:
            self.sending = False
            if error is None:
                self.store.add(request)
                self._save()
                self.name.set_text("")
                self.note.set_text("")
                self._draw()
            else:
                self.sent_error.set_label(error_text(error))
                self.sent_error.set_visible(True)
            self._update_button()

        def signed_in(request, error) -> None:
            if isinstance(error, AccountError):     # the token could not be renewed: send it from this computer only
                background(lambda: self._send(name, note), done)
            else:
                done(request, error)

        if self._member() is None:
            background(lambda: self._send(name, note), done)
        else:
            self.account_state.run(lambda member: self._send(name, note, token=member.token, account=member.email),
                                   signed_in)

    # The list --------------------------------------------------------------------------------

    def refresh(self, *, seen: bool = True) -> None:
        """Each time the section opens: ask the site about the requests (signed in, the account's too), then mark the
        answers as seen (seen=False: the section is not on the screen, the sidebar counts them). Only the asking runs
        in a thread; the answers change the list here, so a request sent meanwhile is kept."""

        self._refresh_reports(seen)
        if self.checking:   # the sidebar opens the section twice for one click (selected, then activated)
            return
        self.store = Store.load(self.store.path)
        if self.store.keep_account(self._email()):
            self._save()
        self._load_others()
        self._seen(seen)
        ids = app_requests.asked_ids(self.store)
        if not ids and self._member() is None:
            self._draw()
            return
        self.checking = True
        self._draw()

        def done(checked, error) -> None:
            self.checking = False
            self.check_error = error
            if error is None:
                self.store.take(checked)
                self.store.keep_account(self._email())   # signed out while the site was asked
                self._save()
            self._seen(seen)
            self._draw()
            if self.again:
                self.again = False
                self.refresh(seen=self.get_mapped())

        def signed_in(checked, error) -> None:
            if isinstance(error, AccountError):     # the token could not be renewed: this computer's requests only
                if ids:
                    background(lambda: self._check(ids), done)
                else:
                    done(Checked(), None)
            else:
                done(checked, error)

        if self._member() is None:
            background(lambda: self._check(ids), done)
            return
        # Removed here before (the window closed before its Undo went, or offline): off the account first.
        pending = self.store.pending_unlink(self._email())

        def work(member):
            gone = self._forget(pending, member.token) if pending and member.email == self._email() else []
            return self._check(ids, token=member.token, account=member.email), gone

        def forgot(result, error) -> None:
            if error is None:
                checked, gone = result
                if gone:
                    self.store.forgotten(gone)
                signed_in(checked, None)
            else:
                signed_in(None, error)

        self.account_state.run(work, forgot)

    def _save(self) -> None:
        try:
            self.store.save()
        except OSError:
            pass

    def _seen(self, seen: bool = True) -> None:
        if not seen:
            self.on_seen(len(self.store.unseen()) + len(self.reports.unseen()))
            return
        if self.store.mark_seen():
            self._save()
        if self.reports.mark_seen():
            self._save_reports()
        self.on_seen(0)

    def _remove(self, request: AppRequest) -> None:
        """Off the list at once, with Undo in a toast instead of a question (owner check 13/12). One the account keeps
        leaves the account too, on the other computers, once the toast is gone without Undo."""

        index = next((i for i, r in enumerate(self.store.requests) if r.id == request.id), 0)
        removed = self.store.remove(request.id)
        self._save()
        self._draw()
        if removed is None:
            return
        email = self._email()
        everywhere = bool(email) and email in (removed.account, removed.linked)
        text = _("Removed %s from the list, on all your computers") if everywhere else _("Removed %s from the list")
        toast = Adw.Toast(title=text % removed.name, button_label=_("Undo"), timeout=8, use_markup=False)
        undone = []

        def undo(_toast) -> None:
            undone.append(True)
            self.store.restore(removed, index)
            self._save()
            self._draw()

        toast.connect("button-clicked", undo)
        toast.connect("dismissed", lambda _toast: undone or self._forget_removed())
        self.add_toast(toast)

    def _forget_removed(self) -> None:
        """Take the requests removed here off the signed-in account; the ones that cannot go now go at the next ask."""

        email = self._email()
        pending = self.store.pending_unlink(email)
        if not pending:
            return

        def done(gone, error) -> None:
            if error is None and gone:
                self.store.forgotten(gone)
                self._save()

        self.account_state.run(lambda member: self._forget(pending, member.token) if member.email == email else [],
                               done)

    def _draw(self) -> None:
        while (child := self.list_box.get_first_child()) is not None:
            self.list_box.remove(child)
        if not self.store.requests:
            return
        listbox = boxed_list()
        for request in self.store.requests:
            listbox.append(self._row(request))
        signed_in = self._member() is not None
        if self.checking:
            description = _("Asking the apps site…")
        elif self.check_error is not None:
            description = error_text(self.check_error, asking=True)
        elif signed_in:
            description = _("The answers come from the Vietnam Linux Family. Found apps install from here. Your "
                            "requests follow your VNLF account, the ones from your other computers too.")
        else:
            description = _("The answers come from the Vietnam Linux Family. Found apps install from here.")
        title = _("Your requests") if signed_in else _("Asked from this computer")
        self.list_box.append(section(title, listbox, description=description))

    def installed_changed(self) -> None:
        """The App Center learned again which apps are installed: a found app's row shows Open or Install."""

        self._draw()

    # The reports (Report this app) ----------------------------------------------------------------

    def reports_changed(self) -> None:
        """A report was just sent (ui/report.py): it joins the list."""

        self.reports = ReportStore.load(self.reports.path)
        self.reports.keep_account(self._email())
        self._draw_reports()

    def _save_reports(self) -> None:
        try:
            self.reports.save()
        except OSError:
            pass

    def _refresh_reports(self, seen: bool) -> None:
        """Ask the site for the reports' status and reply (signed in, the account's too), as for the requests."""

        if self.checking_reports:
            return
        self.reports = ReportStore.load(self.reports.path)
        if self.reports.keep_account(self._email()):
            self._save_reports()
        if not self.reports.reports and self._member() is None:
            self._draw_reports()
            return
        self.checking_reports = True
        self._draw_reports()

        def done(rows, error) -> None:
            self.checking_reports = False
            self.reports_error = error
            if error is None:
                self.reports.take(rows)
                self.reports.keep_account(self._email())   # signed out while the site was asked
                self._save_reports()
            self._seen(seen)
            self._draw_reports()
            if self.reports_again:
                self.reports_again = False
                self._refresh_reports(self.get_mapped())

        def ask(token: str = "", email: str = ""):
            return self._reports_mine(app_reports.device_id(), token=token, account=email)

        def signed_in(rows, error) -> None:
            if isinstance(error, AccountError):     # the token could not be renewed: this computer's reports only
                background(ask, done)
            else:
                done(rows, error)

        if self._member() is None:
            background(ask, done)
        else:
            self.account_state.run(lambda member: ask(member.token, member.email), signed_in)

    def _draw_reports(self) -> None:
        while (child := self.reports_box.get_first_child()) is not None:
            self.reports_box.remove(child)
        if not self.reports.reports:
            return
        listbox = boxed_list()
        for report in self.reports.reports:
            listbox.append(self._report_row(report))
        if self.checking_reports:
            description = _("Asking the apps site…")
        elif self.reports_error is not None:
            description = error_text(self.reports_error, asking=True)
        else:
            description = _("Only the CaramOS team reads them. Its answers show here.")
        self.reports_box.append(section(_("Your reports"), listbox, description=description))

    @staticmethod
    def _report_row(report: ReportStatus) -> Adw.ActionRow:
        from .report import kind_text

        about = [kind_text(report.kind)]
        if report.created and report.account:
            about.append(_("Sent on %s from another computer") % _date(report.created))
        elif report.account:
            about.append(_("Sent from another computer"))
        elif report.created:
            about.append(_("Sent on %s") % _date(report.created))
        subtitle = sentences(about)
        if report.reply:
            subtitle += "\n" + _("CaramOS team: %s") % report.reply
        row = Adw.ActionRow(title=GLib.markup_escape_text(report.app_name or report.app_id),
                            subtitle=GLib.markup_escape_text(subtitle), subtitle_lines=6)
        fixed = report.status == "fixed"
        icon = {"new": "mail-send-symbolic", "looking": "system-search-symbolic", "fixed": "object-select-symbolic",
                "wont_fix": "action-unavailable-symbolic"}.get(report.status, "mail-send-symbolic")
        image = Gtk.Image(icon_name=icon, pixel_size=16, valign=Gtk.Align.CENTER)
        image.add_css_class("success" if fixed else "dim-label")
        row.add_prefix(image)
        state = secondary(app_reports.status_text(report.status), wrap=False)
        state.set_valign(Gtk.Align.CENTER)
        if fixed:
            state.remove_css_class("dim-label")
            state.add_css_class("success")
        row.add_suffix(state)
        return row

    # Help others find ----------------------------------------------------------------------------

    def _load_others(self) -> None:
        fresh = self.others is not None and self.others_error is None \
            and time.monotonic() - self.others_at < OTHERS_EVERY
        if self.loading_others or fresh:
            return
        self.loading_others = True
        self._draw_others()
        mine = {r.id for r in self.store.requests}

        def done(others, error) -> None:
            self.loading_others = False
            self.others_error = error
            if error is None:
                self.others, self.others_at = others, time.monotonic()
            self._draw_others()

        background(lambda: self._open_requests(skip=mine), done)

    def _draw_others(self) -> None:
        while (child := self.others_box.get_first_child()) is not None:
            self.others_box.remove(child)
        mine = {r.id for r in self.store.requests}
        others = [other for other in self.others or [] if other.id not in mine]
        listbox = boxed_list()
        for other in others:
            listbox.append(self._other_row(other))
        help_row = _help_page_row()
        listbox.append(help_row)
        listbox.connect("row-activated", lambda widget, row: open_uri(widget, app_requests.HELP_PAGE)
                        if row is help_row else None)
        if self.others is None and self.others_error is not None:
            description = _("Could not read the list from the apps site. Try again later.")
        elif self.others is None:
            description = _("Asking the apps site…")
        elif not others:
            description = _("Nobody is looking for an app right now. The Community help page also lists the Windows "
                            "programs people need a replacement for.")
        elif self.account_state is None:
            description = _("Other CaramOS users are looking for these apps. Know the app's Linux version, or a Linux "
                            "app that does its job? Press Suggest: the Community help page opens, and you suggest "
                            "there with your VNLF account.")
        elif self.account_state.account is None:
            description = _("Other CaramOS users are looking for these apps. Know the app's Linux version, or a Linux "
                            "app that does its job? Sign in with your VNLF account, then press Suggest.")
        else:
            description = _("Other CaramOS users are looking for these apps. Know the app's Linux version, or a Linux "
                            "app that does its job? Press Suggest and pick it: a moderator reads the suggestions and "
                            "answers everyone who asked.")
        group = section(_("Help others find"), listbox, description=description)
        if self.account_state is not None and self.account_state.account is None:
            sign_in = Gtk.Button(label=_("Sign in"), halign=Gtk.Align.START, margin_top=8)
            sign_in.add_css_class("suggested-action")
            sign_in.connect("clicked", lambda _button: ask_sign_in(self, self.account_state))
            group.insert_child_after(sign_in, group.get_first_child().get_next_sibling())
        self.others_box.append(group)

    def _other_row(self, other: OpenRequest) -> Adw.ActionRow:
        about = list(other.notes)
        if other.suggested:
            about.append(_("Suggested: %s") % ", ".join(other.suggested))
        row = Adw.ActionRow(title=GLib.markup_escape_text(other.name),
                            subtitle=GLib.markup_escape_text(sentences(about)), subtitle_lines=2)
        image = Gtk.Image(icon_name="system-search-symbolic", pixel_size=16, valign=Gtk.Align.CENTER)
        image.add_css_class("dim-label")
        row.add_prefix(image)
        count = secondary(ngettext("%d ask", "%d asks", other.ask_count) % other.ask_count, wrap=False)
        count.set_valign(Gtk.Align.CENTER)
        row.add_suffix(count)
        button = Gtk.Button(label=_("Suggest"), valign=Gtk.Align.CENTER)
        button.set_tooltip_text(_("Suggest an app for %s on the apps site") % other.name)
        button.connect("clicked", lambda _button, o=other: self._suggest(o))
        row.add_suffix(button)
        return row

    def _suggest(self, other: OpenRequest) -> None:
        state = self.account_state
        if state is None or self.search_apps is None:
            open_uri(self, other.help_url)
        elif state.account is None:
            ask_sign_in(self, state, then=lambda _account: self._suggest(other))
        else:
            SuggestDialog(state, other, search=self.search_apps, on_sent=self._suggested).present(self)

    def _suggested(self, other: OpenRequest, app_name: str) -> None:
        self.on_toast(_("Suggested %(app)s for %(request)s. Thank you!") % {"app": app_name, "request": other.name})
        self.others_at = 0.0
        self._load_others()

    def _row(self, request: AppRequest) -> Adw.ActionRow:
        about = [request.note] if request.note else []
        if request.app is not None and request.app.name.casefold() != request.name.casefold():
            about.insert(0, _("Found as %s") % request.app.name)
        if request.asked and request.account:
            about.append(_("Asked on %s from another computer") % _date(request.asked))
        elif request.account:
            about.append(_("Asked from another computer"))
        elif request.asked:
            about.append(_("Asked on %s") % _date(request.asked))
        row = Adw.ActionRow(title=GLib.markup_escape_text(request.name),
                            subtitle=GLib.markup_escape_text(sentences(about)), subtitle_lines=2)
        icon = {"searching": "system-search-symbolic", "found": "object-select-symbolic",
                "no_linux": "action-unavailable-symbolic", "closed": "window-close-symbolic"}[request.state]
        is_found = request.state == "found"
        image = Gtk.Image(icon_name=icon, pixel_size=16, valign=Gtk.Align.CENTER)
        image.add_css_class("success" if is_found else "dim-label")
        row.add_prefix(image)
        state = secondary(state_text(request), wrap=False)
        state.set_valign(Gtk.Align.CENTER)
        if is_found:
            state.remove_css_class("dim-label")
            state.add_css_class("success")
        row.add_suffix(state)
        app = request.app
        if request.state == "found" and app is not None:
            open_app = self.opener(app.install_id) if app.install_id else None
            if open_app is not None:
                # Found and installed already (from Find apps, or before the answer came): Open, as its page shows.
                button = Gtk.Button(label=_("Open"), valign=Gtk.Align.CENTER)
                button.set_tooltip_text(_("Open %s") % app.name)
                button.connect("clicked", lambda _button, run=open_app: run())
            elif app.link:
                button = Gtk.Button(label=_("Install"), valign=Gtk.Align.CENTER)
                button.add_css_class("suggested-action")
                button.set_tooltip_text(_("Install %s") % app.name)
                button.connect("clicked", lambda _button, link=app.link: self.on_install(link))
            else:
                button = Gtk.Button(label=_("See the page"), valign=Gtk.Align.CENTER)
                button.set_tooltip_text(_("Open the page of %s on the VNLF apps site") % app.name)
                button.connect("clicked", lambda _button, url=app.url: open_uri(self, url))
            row.add_suffix(button)
        remove = Gtk.Button(icon_name="window-close-symbolic", valign=Gtk.Align.CENTER,
                            tooltip_text=_("Remove from this list"))
        remove.add_css_class("flat")
        remove.connect("clicked", lambda _button, r=request: self._remove(r))
        row.add_suffix(remove)
        return row


def _help_page_row() -> Gtk.ListBoxRow:
    """The last row of Help others find: the site's Community help page, in the web browser."""

    row = Gtk.ListBoxRow(activatable=True)
    row.add_css_class("text-row")
    box = Gtk.Box(spacing=12)
    column = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2, hexpand=True)
    column.append(label(_("See all on the Community help page"), "row-title"))
    column.append(secondary(display_url(app_requests.HELP_PAGE), lines=1))
    box.append(column)
    icon = themed_image("adw-external-link-symbolic", "external-link-symbolic")
    icon.set_valign(Gtk.Align.CENTER)
    box.append(icon)
    row.set_child(box)
    row.set_tooltip_text(_("Open %s in the web browser") % display_url(app_requests.HELP_PAGE))
    return row


class SuggestDialog(Adw.Dialog):
    """Pick the site's app that answers someone's request; the site keeps the suggestion for its moderators."""

    SEARCH_DELAY = 300   # ms after the last key

    def __init__(self, state: AccountState, other: OpenRequest, *, search: Callable[[str], list],
                 on_sent: Callable[[OpenRequest, str], None]) -> None:
        super().__init__(title=_("Suggest an app for %s") % other.name, content_width=520, content_height=560)
        self.state = state
        self.other = other
        self._search = search
        self.on_sent = on_sent
        self.sending = False
        self._typed = 0
        self._timer = 0

        intro = secondary(_("Which app is the Linux version of %s, or a Linux app that does its job? Pick one of the "
                            "apps site's apps.") % other.name)
        self.entry = Gtk.SearchEntry(placeholder_text=_("Search the apps site, e.g. LibreOffice"), hexpand=True)
        self.entry.connect("search-changed", lambda _entry: self._typed_now())
        # The word Lotus still holds in the box counts as typed (Find apps does the same).
        self.preedit = Preedit(self.entry, self._typed_now)
        self.results = boxed_list()
        self.results.connect("row-activated", lambda _list, row: self._pick(row))
        self.results.set_visible(False)
        self.status = secondary("")
        self.status.set_visible(False)
        self.resend = Gtk.Button(label=_("Send the confirmation email again"), halign=Gtk.Align.START, visible=False)
        self.resend.connect("clicked", lambda _button: self._resend())
        missing = Gtk.Button(label=_("Not on the apps site? Submit the app"), halign=Gtk.Align.START)
        missing.add_css_class("flat")
        missing.connect("clicked", lambda _button: open_uri(self, account.SUBMIT_URL))

        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12, margin_top=12, margin_bottom=24,
                      margin_start=24, margin_end=24)
        box.append(intro)
        if other.notes:
            box.append(secondary(_("What they use it for: %s") % "; ".join(other.notes)))
        for widget in (self.entry, self.status, self.resend, self.results, missing):
            box.append(widget)
        view = Adw.ToolbarView(content=scrolled(box))
        view.add_top_bar(Adw.HeaderBar())
        self.set_child(view)
        self.set_focus(self.entry)
        self.connect("closed", lambda _dialog: self._stop_timer())

    def _say(self, text: str, *, error: bool = False) -> None:
        self.status.set_label(text)
        self.status.set_visible(bool(text))
        (self.status.add_css_class if error else self.status.remove_css_class)("error")

    def _stop_timer(self) -> None:
        if self._timer:
            GLib.source_remove(self._timer)
            self._timer = 0

    def _typed_now(self) -> None:
        self._stop_timer()
        self._timer = GLib.timeout_add(self.SEARCH_DELAY, self._run_search)

    def _run_search(self) -> bool:
        self._timer = 0
        query = self.preedit.shown_text().strip()
        self._typed += 1
        typed = self._typed
        if len(query) < 2:
            self._show([])
            self._say("")
            return False
        self._say(_("Searching…"))

        def done(apps, error) -> None:
            if typed != self._typed or self.sending:
                return
            if error is not None:
                self._say(_("Could not search the apps site. Try again later."), error=True)
                return
            self._show(apps[:8])
            self._say("" if apps else _("Nothing found on the apps site."))

        background(lambda: self._search(query), done)
        return False

    def _show(self, apps: list) -> None:
        while (child := self.results.get_first_child()) is not None:
            self.results.remove(child)
        for app in apps:
            row = Adw.ActionRow(title=GLib.markup_escape_text(app.name),
                                subtitle=GLib.markup_escape_text(app.short_desc), subtitle_lines=1, activatable=True)
            row.add_suffix(Gtk.Image(icon_name="go-next-symbolic", valign=Gtk.Align.CENTER))
            row.app = app
            self.results.append(row)
        self.results.set_visible(bool(apps))

    def _pick(self, row: Gtk.ListBoxRow) -> None:
        app = getattr(row, "app", None)
        if app is None or self.sending:
            return
        self.sending = True
        self.results.set_sensitive(False)
        self.resend.set_visible(False)
        self._say(_("Sending…"))

        def done(_result, error) -> None:
            self.sending = False
            self.results.set_sensitive(True)
            if error is None:
                self.state.confirmed()
                self.close()
                self.on_sent(self.other, app.name)
                return
            self._say(account_error_text(error), error=True)
            unverified = isinstance(error, account.AccountError) and error.kind == "unverified"
            self.resend.set_visible(unverified)
            if isinstance(error, account.AccountError) and error.kind == "expired":
                self.close()

        self.state.run(lambda signed_in: account.suggest(signed_in, self.other.id, app.slug, http=self.state.http),
                       done)

    def _resend(self) -> None:
        self.resend.set_sensitive(False)

        def done(verified, error) -> None:
            if error is not None:
                self._say(account_error_text(error), error=True)
            elif verified:
                self.state.confirmed()
                self.resend.set_visible(False)
                self._say(_("Your email is confirmed. Pick the app again."))
            else:
                self._say(_("Sent. Open the link in the email, then pick the app again."))

        self.state.run(lambda signed_in: account.resend_email(signed_in, http=self.state.http, locale=locale()), done)
