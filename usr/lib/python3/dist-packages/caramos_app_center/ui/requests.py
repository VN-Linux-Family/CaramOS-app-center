"""Ask for an app (owner 2026-12-11): the form that sends a request to the VNLF apps site, and this computer's requests
with what became of each one: being looked for, found (with Install), no Linux version yet; a public one opens its page
in Help others find (ui/help_board.py), where people comment on it, and says how many comments are new. Signed in, the
requests follow the account (owner 2026-12-12): sent with its token, and the list brings the ones asked on the person's
other computers; signing in asks the site again, signing out takes the account's off the list. The work without GTK is
in app_requests.py. Find apps opens this section, with the words typed there, when a search finds nothing.

The site is asked at most every ASK_EVERY, however often the section opens: each answer runs its API and database.

The reports sent with Report this app (owner 2026-12-12, ui/report.py) are listed here too, with the CaramOS team's
status and reply: this section is the one place where the person hears back. They follow the account the same way
(app_reports.py).
"""

from __future__ import annotations

import datetime
from collections.abc import Callable
from dataclasses import replace

from gi.repository import Adw, GLib, Gtk

from .. import app_reports, app_requests
from ..account import Account, AccountError
from ..app_reports import ReportStatus, ReportStore
from ..app_requests import AppRequest, Checked, RequestError, Store
from ..i18n import _, ngettext
from .account import AccountState
from .common import background, boxed_list, clamp, open_uri, page_box, scrolled, secondary, section

ASK_EVERY = 10 * 60   # seconds before the section asks the site again what became of the requests and reports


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


def _with_seen(now: list[AppRequest], saved: list[AppRequest]) -> list[AppRequest]:
    seen = {r.id: r for r in saved}
    return [replace(r, comments=seen[r.id].comments, comments_seen=seen[r.id].comments_seen, listed=seen[r.id].listed)
            if r.id in seen else r for r in now]


def comments_label(count: int, new: int = 0) -> Gtk.Label:
    """"3 comments", or "2 new comments" in green."""

    text = ngettext("%d new comment", "%d new comments", new) % new if new else \
        ngettext("%d comment", "%d comments", count) % count
    widget = secondary(text, wrap=False)
    widget.set_valign(Gtk.Align.CENTER)
    if new:
        widget.remove_css_class("dim-label")
        widget.add_css_class("success")
    return widget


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
                 account_state: AccountState | None = None, on_open: Callable[[AppRequest], None] | None = None,
                 reports: ReportStore | None = None, reports_mine=app_reports.mine,
                 add_toast: Callable[[Adw.Toast], None] | None = None,
                 opener: Callable[[str], Callable[[], None] | None] | None = None) -> None:
        """on_install(link): open an install link (caramos-app://install/<id>) in the App Center. on_seen(n): the number
        of requests and reports with an answer not seen yet, or with new comments, for the sidebar. on_open(request):
        open the page of a public request, with its comments (Help others find).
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
        self.account_state = account_state
        self.on_open = on_open or (lambda _request: None)
        self.add_toast = add_toast or (lambda _toast: None)
        # Takes requests off the account (a thread): the ids it took off.
        self._forget = lambda ids, token: app_requests.forget_all(ids, token=token)
        self.sending = False
        self.checking = False
        self.again = False      # the account changed while the site was being asked: ask again after
        self.check_error: Exception | None = None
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
        page = page_box()
        page.append(ask)
        page.append(self.list_box)
        page.append(self.reports_box)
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
        if self._email() == self.account_email:
            return     # the same account (new tokens, a confirmed email): nothing to ask
        self.account_email = self._email()
        if self.checking:
            self.again = True
        else:
            self.refresh(seen=self.get_mapped(), now=True)
        if self.checking_reports:
            self.reports_again = True

    def _draw_privacy(self) -> None:
        if self._member() is None:
            self.privacy.set_label(_("Sends only the name and the note you type: nothing about you or this computer. Everyone "
                                     "can see the name, to help find the app."))
        else:
            self.privacy.set_label(_("Sends the name and the note you type, and keeps the request in your VNLF account: "
                                     "your other computers signed in to it show it too. Everyone can see the name, "
                                     "to help find the app."))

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

    def refresh(self, *, seen: bool = True, now: bool = False) -> None:
        """Each time the section opens: ask the site about the requests (signed in, the account's too), when it was not
        asked in the last ASK_EVERY (now: whenever that was, the account changed), then mark the answers as seen
        (seen=False: the section is not on the screen, the sidebar counts them). Only the asking runs in a thread; the
        answers change the list here, so a request sent meanwhile is kept."""

        self._refresh_reports(seen, now)
        if self.checking:   # the sidebar opens the section twice for one click (selected, then activated)
            return
        self.store = Store.load(self.store.path)
        if self.store.keep_account(self._email()):
            self._save()
        self._seen(seen)
        ids = app_requests.asked_ids(self.store)
        recent = app_requests.recently_checked(self.store, ASK_EVERY) and self.check_error is None \
            and not self.store.pending_unlink(self._email())
        if (not ids and self._member() is None) or (recent and not now):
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
                self.refresh(seen=self.get_mapped(), now=True)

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
        if seen and self.store.mark_seen():
            self._save()
        if seen and self.reports.mark_seen():
            self._save_reports()
        # New comments stay counted until their request's page opens.
        self.on_seen(self.store.news() + len(self.reports.unseen()))

    def store_changed(self) -> None:
        """Help others find saved the store: the person read or wrote comments on one of these requests."""

        if self.checking:   # the answer on its way is saved over this list: put both in it
            self.store.requests = _with_seen(self.store.requests, Store.load(self.store.path).requests)
        else:
            self.store = Store.load(self.store.path)
        self._seen(False)
        self._draw()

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
        listbox.connect("row-activated", lambda _list, row: self.on_open(row.request))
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

    def _refresh_reports(self, seen: bool, now: bool = False) -> None:
        """Ask the site for the reports' status and reply (signed in, the account's too), as for the requests."""

        if self.checking_reports:
            return
        self.reports = ReportStore.load(self.reports.path)
        if self.reports.keep_account(self._email()):
            self._save_reports()
        recent = app_requests.recently_checked(self.reports, ASK_EVERY) and self.reports_error is None
        if (not self.reports.reports and self._member() is None) or (recent and not now):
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
                self._refresh_reports(self.get_mapped(), True)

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

    # A row -------------------------------------------------------------------------------------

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
        if request.state == "searching" and request.listed is False:
            about.append(_("Others see it once a moderator has read the name"))
        row = Adw.ActionRow(title=GLib.markup_escape_text(request.name),
                            subtitle=GLib.markup_escape_text(sentences(about)), subtitle_lines=2)
        icon = {"searching": "system-search-symbolic", "found": "object-select-symbolic",
                "no_linux": "action-unavailable-symbolic", "closed": "window-close-symbolic"}[request.state]
        is_found = request.state == "found"
        image = Gtk.Image(icon_name=icon, pixel_size=16, valign=Gtk.Align.CENTER)
        image.add_css_class("success" if is_found else "dim-label")
        row.add_prefix(image)
        row.request = request
        if request.listed:
            row.set_activatable(True)
            row.set_tooltip_text(_("Open the page of %s, with its comments") % request.name)
        if request.comments:
            row.add_suffix(comments_label(request.comments, request.new_comments))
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
