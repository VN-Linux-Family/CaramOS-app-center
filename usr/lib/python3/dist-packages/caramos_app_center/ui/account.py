"""The account in the App Center's window (owner 2026-12-12): the button at the bottom of the sidebar, the sign-in
dialog, and AccountState, which the sections that need a member share (Ask for an app, Back up apps). The work without
GTK is in account.py.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import replace
from pathlib import Path

from gi.repository import Adw, Gtk

from .. import account
from ..account import Account, AccountError
from ..i18n import _
from .common import background, boxed_list, label, open_uri, secondary

DIALOG_WIDTH = 420


def error_text(error: Exception) -> str:
    kind = error.kind if isinstance(error, AccountError) else "refused"
    return {
        "network": _("Could not reach the apps site. Check the Internet connection and try again."),
        "wrong": _("The email or the password is not right."),
        "expired": _("You were signed out. Sign in again."),
        "unverified": _("Confirm your email first: open the link the apps site sent you."),
        "rate-limited": _("Too many tries today. Try again tomorrow."),
        "not-found": _("It is no longer on the apps site."),
    }.get(kind, _("The apps site did not take it. Try again later."))


def plain_typing(row: Gtk.Editable) -> None:
    """Letters exactly as typed, without the input method: Vietnamese typing (Lotus, Telex) put a tone mark on the "e"
    of ".test" in an email (seen on CaramOS 1.5.4, 12/12). Emails and passwords have no Vietnamese letters."""

    text = row.get_delegate()
    if text is not None:
        text.set_property("im-module", "gtk-im-context-simple")


class AccountState:
    """The account the window uses: signed in or not, and who wants to know when that changes."""

    def __init__(self, *, path: Path | None = None, http=account._http) -> None:
        self.path = path
        self.http = http
        self.account: Account | None = account.load(path)
        self._listeners: list[Callable[[Account | None], None]] = []

    def connect(self, callback: Callable[[Account | None], None]) -> None:
        self._listeners.append(callback)

    def set(self, value: Account | None) -> None:
        self._keep(value)
        for callback in list(self._listeners):
            callback(self.account)

    def _keep(self, value: Account | None) -> None:
        self.account = value
        try:
            if value is None:
                account.forget(self.path)
            else:
                account.save(value, self.path)
        except OSError:
            pass

    def sign_out(self) -> None:
        self.set(None)

    def run(self, work: Callable[[Account], object], done: Callable[[object, Exception | None], None]) -> None:
        """work(account) in a thread, with a token traded for a new one when it is a day old; then done(result,
        error) here. A token the site no longer takes signs out."""

        signed_in = self.account
        if signed_in is None:
            done(None, AccountError("expired"))
            return

        def job():
            fresh = account.refreshed(signed_in, http=self.http)
            return fresh, work(fresh)

        def finished(result, error) -> None:
            if error is not None:
                if isinstance(error, AccountError) and error.kind == "expired" and self.account is signed_in:
                    self.set(None)
                done(None, error)
                return
            fresh, value = result
            if fresh is not signed_in and self.account is signed_in:
                if (fresh.email, fresh.name, fresh.verified) == (signed_in.email, signed_in.name, signed_in.verified):
                    self._keep(fresh)      # only the token changed: nobody needs to know
                else:
                    self.set(fresh)
            done(value, None)

        background(job, finished)

    def confirmed(self) -> None:
        """The site took something only confirmed members may do: the email is confirmed."""

        if self.account is not None and not self.account.verified:
            self.set(replace(self.account, verified=True))


class SignInDialog(Adw.Dialog):
    def __init__(self, state: AccountState, *, reason: str = "",
                 on_signed_in: Callable[[Account], None] | None = None, sign_in=account.sign_in) -> None:
        super().__init__(title=_("Sign in"), content_width=DIALOG_WIDTH)
        self.state = state
        self.on_signed_in = on_signed_in
        self._sign_in = sign_in
        self.busy = False

        self.email = Adw.EntryRow(title=_("Email"))
        self.email.set_input_purpose(Gtk.InputPurpose.EMAIL)
        self.password = Adw.PasswordEntryRow(title=_("Password"))
        for row in (self.email, self.password):
            plain_typing(row)
            row.connect("changed", lambda *_args: self._update())
            row.connect("entry-activated", lambda *_args: self._submit())
        form = boxed_list()
        form.append(self.email)
        form.append(self.password)

        self.button = Gtk.Button(label=_("Sign in"))
        self.button.add_css_class("suggested-action")
        self.button.connect("clicked", lambda _button: self._submit())
        self.error = secondary("")
        self.error.add_css_class("error")
        self.error.set_visible(False)

        links = Gtk.Box(spacing=6, halign=Gtk.Align.CENTER)
        for text, url in ((_("Create an account"), account.REGISTER_URL), (_("Forgot the password?"), account.FORGOT_URL)):
            link = Gtk.Button(label=text)
            link.add_css_class("flat")
            link.set_tooltip_text(_("Open %s in the web browser") % url.split("://", 1)[-1])
            link.connect("clicked", lambda _button, u=url: open_uri(self, u))
            links.append(link)

        intro = secondary(reason or _("Sign in with your account on the VNLF apps site (apps.vietnamlinuxfamily.net) to "
                                      "suggest apps for others and to keep your app list in the account."))
        privacy = secondary(_("The password goes only to the apps site to sign in. The App Center does not keep it."))
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12, margin_top=12, margin_bottom=24,
                      margin_start=24, margin_end=24)
        for widget in (intro, form, self.error, self.button, links, privacy):
            box.append(widget)
        view = Adw.ToolbarView(content=box)
        view.add_top_bar(Adw.HeaderBar())
        self.set_child(view)
        self.set_focus(self.email)
        self._update()

    def _update(self) -> None:
        ready = account.email_ok(self.email.get_text()) and bool(self.password.get_text())
        self.button.set_label(_("Signing in…") if self.busy else _("Sign in"))
        self.button.set_sensitive(ready and not self.busy)

    def _submit(self) -> None:
        if self.busy or not self.button.get_sensitive():
            return
        email, password = self.email.get_text(), self.password.get_text()
        self.busy = True
        self.error.set_visible(False)
        self._update()

        def done(signed_in, error) -> None:
            self.busy = False
            if error is None:
                self.state.set(signed_in)
                self.close()
                if self.on_signed_in is not None:
                    self.on_signed_in(signed_in)
                return
            self.error.set_label(error_text(error))
            self.error.set_visible(True)
            self.password.set_text("")
            self._update()

        background(lambda: self._sign_in(email, password, http=self.state.http), done)


def ask_sign_in(parent: Gtk.Widget, state: AccountState, *, reason: str = "",
                then: Callable[[Account], None] | None = None) -> SignInDialog:
    dialog = SignInDialog(state, reason=reason, on_signed_in=then)
    dialog.present(parent)
    return dialog


class AccountButton(Gtk.Button):
    """The bottom of the sidebar: "Sign in", or the member's name; signed in, a click shows the account and Sign out."""

    def __init__(self, state: AccountState) -> None:
        super().__init__(margin_start=6, margin_end=6, margin_top=6, margin_bottom=6)
        self.add_css_class("flat")
        self.state = state
        self.icon = Gtk.Image(icon_name="avatar-default-symbolic", pixel_size=16, valign=Gtk.Align.CENTER)
        self.title = label("", "row-title", lines=1)
        self.subtitle = secondary("", lines=1)
        column = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, valign=Gtk.Align.CENTER, hexpand=True)
        column.append(self.title)
        column.append(self.subtitle)
        box = Gtk.Box(spacing=12, margin_start=4)
        box.append(self.icon)
        box.append(column)
        self.set_child(box)
        self.popover = Gtk.Popover()
        self.popover.set_parent(self)
        self.connect("clicked", lambda _button: self._clicked())
        self.connect("destroy", lambda _button: self.popover.unparent())
        state.connect(lambda _account: self._draw())
        self._draw()

    def _draw(self) -> None:
        signed_in = self.state.account
        if signed_in is None:
            self.title.set_label(_("Sign in"))
            self.subtitle.set_label(_("Suggest apps, back up to the account"))
            self.set_tooltip_text(_("Sign in with your account on the VNLF apps site"))
        else:
            self.title.set_label(signed_in.name or signed_in.email)
            self.subtitle.set_label(signed_in.email if signed_in.name else _("Signed in"))
            self.set_tooltip_text(_("Your account on the VNLF apps site"))

    def _clicked(self) -> None:
        if self.state.account is None:
            ask_sign_in(self, self.state)
            return
        self.popover.set_child(self._account_box(self.state.account))
        self.popover.popup()

    def _account_box(self, signed_in: Account) -> Gtk.Widget:
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6, margin_top=6, margin_bottom=6, margin_start=6,
                      margin_end=6, width_request=240)
        box.append(label(signed_in.name or signed_in.email, "row-title", lines=1))
        if signed_in.name:
            box.append(secondary(signed_in.email, lines=1))
        if not signed_in.verified:
            box.append(secondary(_("Email not confirmed yet: suggesting apps and backups need it.")))
            resend = Gtk.Button(label=_("Send the confirmation email again"))
            resend.connect("clicked", lambda button: self._resend(button))
            box.append(resend)
        page = Gtk.Button(label=_("Open the apps site"))
        page.connect("clicked", lambda _button: (self.popover.popdown(), open_uri(self, account.SITE + "/profile")))
        box.append(page)
        out = Gtk.Button(label=_("Sign out"))
        out.connect("clicked", lambda _button: (self.popover.popdown(), self.state.sign_out()))
        box.append(out)
        return box

    def _resend(self, button: Gtk.Button) -> None:
        button.set_sensitive(False)

        def done(verified, error) -> None:
            if error is not None:
                button.set_label(error_text(error) if not (isinstance(error, AccountError) and
                                                           error.kind == "rate-limited")
                                 else _("Sent a moment ago. Check the mailbox."))
                return
            if verified:
                self.state.confirmed()
                self.popover.popdown()
                return
            button.set_label(_("Sent. Check the mailbox."))

        self.state.run(lambda signed_in: account.resend_email(signed_in, http=self.state.http), done)
