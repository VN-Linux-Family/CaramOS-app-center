"""The account in the App Center's window (owner 2026-12-12): the button at the bottom of the sidebar, the sign-in
dialog, and AccountState, which the sections that need a member share (Ask for an app, Back up apps). The account is
the VNLF account (VNLF ID); the work without GTK is in account.py.

The sign-in dialog asks for the email (or username) and the password itself (the owner's choice); Google and Discord
open the web browser, and so does an account that must confirm its email first.
"""

from __future__ import annotations

import threading
from collections.abc import Callable
from dataclasses import replace
from pathlib import Path

from gi.repository import Adw, GLib, Gtk

from .. import account, catalog
from ..account import Account, AccountError
from ..i18n import _, ui_language
from .common import background, boxed_list, label, open_uri, secondary

DIALOG_WIDTH = 420


def error_text(error: Exception) -> str:
    kind = error.kind if isinstance(error, AccountError) else "refused"
    return {
        "network": _("Could not connect. Check the Internet connection and try again."),
        "wrong": _("The email, username or password is not right."),
        "expired": _("You were signed out. Sign in again."),
        "unverified": _("Confirm your email first: open the link VNLF ID sent you."),
        "rate-limited": _("Too many tries. Wait a few minutes and try again."),
        "unavailable": _("VNLF Social cannot check this old password just now. Try again in a few minutes, sign in "
                         "with Google or Discord, or set a new password with \"Forgot the password?\"."),
        "cancelled": _("Signing in was cancelled."),
        "not-found": _("It is no longer on the apps site."),
    }.get(kind, _("It did not work. Try again later."))


def plain_typing(row: Gtk.Editable) -> None:
    """Letters exactly as typed, without the input method: Vietnamese typing (Lotus, Telex) put a tone mark on the "e"
    of ".test" in an email (seen on CaramOS 1.5.4, 12/12). Emails, usernames and passwords have no Vietnamese letters."""

    text = row.get_delegate()
    if text is not None:
        text.set_property("im-module", "gtk-im-context-simple")


def locale() -> str:
    return "vi" if ui_language() == "vi" else "en"


class AccountState:
    """The account the window uses: signed in or not, and who wants to know when that changes."""

    def __init__(self, *, path: Path | None = None, http=account._http) -> None:
        self.path = path
        self.http = http
        self.account: Account | None = account.load(path)
        self._listeners: list[Callable[[Account | None], None]] = []
        self._renewing = threading.Lock()
        self._stale = False      # the email was confirmed: the next run takes new tokens that say so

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
        old = self.account
        self.set(None)
        if old is not None:
            background(lambda: account.revoke(old, http=self.http), lambda _result, _error: None)

    def run(self, work: Callable[[Account], object], done: Callable[[object, Exception | None], None]) -> None:
        """work(account) in a thread, with new tokens when the access token runs out; then done(result, error) here.
        Runs renew one at a time, with the other App Center processes too (account.renewing), and take the tokens one
        of them renewed: VNLF ID takes each refresh token once. A refresh token VNLF ID no longer takes signs out."""

        signed_in = self.account
        if signed_in is None:
            done(None, AccountError("expired"))
            return
        used: list[Account] = []

        def job():
            with self._renewing, account.renewing(self.path):
                current = self.account
                if current is None:
                    raise AccountError("expired")
                # The login check of "Ask for an app" (its own process) may have renewed the tokens meanwhile.
                current = self.account = account.newest(current, self.path)
                used.append(current)
                fresh = account.refreshed(current, http=self.http, force=self._stale)
                if fresh is not current:
                    self._stale = False
                    self.account = fresh
                    try:
                        account.save(fresh, self.path)
                    except OSError:
                        pass
            return fresh, work(fresh)

        def finished(result, error) -> None:
            if error is not None:
                if isinstance(error, AccountError) and error.kind == "expired" and self.account is not None and \
                        (self.account is signed_in or self.account in used):
                    self.set(None)
                done(None, error)
                return
            fresh, value = result
            if (fresh.email, fresh.name, fresh.verified, fresh.username) != \
                    (signed_in.email, signed_in.name, signed_in.verified, signed_in.username) and self.account is fresh:
                self.set(fresh)
            done(value, None)

        background(job, finished)

    def confirmed(self) -> None:
        """The email is confirmed (the site took something only confirmed members may do, or VNLF ID said so)."""

        if self.account is not None and not self.account.verified:
            self._stale = True
            self.set(replace(self.account, verified=True))


def provider_icon(name: str) -> Gtk.Image:
    image = Gtk.Image.new_from_file(str(catalog.data_dir() / "icons" / f"sign-in-{name}.svg"))
    image.set_pixel_size(18)
    return image


class SignInDialog(Adw.Dialog):
    def __init__(self, state: AccountState, *,
                 on_signed_in: Callable[[Account], None] | None = None, sign_in=account.sign_in,
                 browser_sign_in=account.browser_sign_in) -> None:
        super().__init__(title=_("Sign in"), content_width=DIALOG_WIDTH)
        self.state = state
        self.on_signed_in = on_signed_in
        self._sign_in = sign_in
        self._browser_sign_in = browser_sign_in
        self.busy = False
        self.cancel: threading.Event | None = None

        self.login = Adw.EntryRow(title=_("Email or username"))
        self.password = Adw.PasswordEntryRow(title=_("Password"))
        for row in (self.login, self.password):
            plain_typing(row)
            row.connect("changed", lambda *_args: self._update())
            row.connect("entry-activated", lambda *_args: self._submit())
        form = boxed_list()
        form.append(self.login)
        form.append(self.password)

        self.button = Gtk.Button(label=_("Sign in"))
        self.button.add_css_class("suggested-action")
        self.button.connect("clicked", lambda _button: self._submit())
        self.error = secondary("")
        self.error.add_css_class("error")
        self.error.set_visible(False)

        others = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        self.providers: dict[str, Gtk.Button] = {}
        for key, text in (("google", _("Continue with Google")), ("discord", _("Continue with Discord"))):
            inside = Gtk.Box(spacing=8, halign=Gtk.Align.CENTER)
            inside.append(provider_icon(key))
            inside.append(Gtk.Label(label=text))
            button = Gtk.Button(child=inside)
            button.set_tooltip_text(_("Opens the web browser to sign in"))
            button.connect("clicked", lambda _button, k=key: self._browser(k))
            self.providers[key] = button
            others.append(button)

        links = Gtk.Box(spacing=6, halign=Gtk.Align.CENTER)
        for text, path in ((_("Create an account"), "/register"), (_("Forgot the password?"), "/forgot")):
            url = account.vnlf_url(path)
            link = Gtk.Button(label=text)
            link.add_css_class("flat")
            link.set_tooltip_text(_("Open %s in the web browser") % url.split("://", 1)[-1])
            link.connect("clicked", lambda _button, u=url: open_uri(self, u))
            links.append(link)

        either = secondary(_("or"))
        either.set_halign(Gtk.Align.CENTER)
        # Already signed in to VNLF ID in the browser (vietnamlinuxfamily.net, the apps site): one click, the
        # browser comes straight back with no question. No provider: VNLF ID's own page otherwise. A quiet extra
        # at the very bottom (owner 2026-12-12: "nó là phụ thôi").
        inside = Gtk.Box(spacing=6, halign=Gtk.Align.CENTER)
        inside.append(Gtk.Image.new_from_icon_name("web-browser-symbolic"))
        inside.append(Gtk.Label(label=_("Sign in with VNLF SSO")))
        self.in_browser = Gtk.Button(child=inside, halign=Gtk.Align.CENTER)
        self.in_browser.add_css_class("flat")
        self.in_browser.add_css_class("dim-label")
        self.in_browser.set_tooltip_text(_("Uses the VNLF account you are signed in with in the web browser"))
        self.in_browser.connect("clicked", lambda _button: self._browser(None))

        self.form = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        for widget in (form, self.error, self.button, either, others, links, self.in_browser):
            self.form.append(widget)

        # Google, Discord, or an email to confirm first: the browser signs in, this waits.
        self.spinner = Gtk.Spinner()
        self.waiting = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12, visible=False, vexpand=True,
                               valign=Gtk.Align.CENTER)
        self.waiting.append(self.spinner)
        title = label(_("Finish signing in in the web browser"), "row-title")
        title.set_halign(Gtk.Align.CENTER)
        self.waiting.append(title)
        stop = Gtk.Button(label=_("Cancel"), halign=Gtk.Align.CENTER)
        stop.connect("clicked", lambda _button: self._stop())
        self.waiting.append(stop)

        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, margin_top=12, margin_bottom=24, margin_start=24,
                      margin_end=24)
        box.append(self.form)
        box.append(self.waiting)
        view = Adw.ToolbarView(content=box)
        view.add_top_bar(Adw.HeaderBar())
        self.set_child(view)
        self.set_focus(self.login)
        self.connect("closed", lambda _dialog: self._stop())
        self._update()

    def _show(self, waiting: bool) -> None:
        self.form.set_visible(not waiting)
        self.waiting.set_visible(waiting)
        if waiting:
            self.spinner.start()
        else:
            self.spinner.stop()

    def _update(self) -> None:
        ready = account.login_ok(self.login.get_text()) and bool(self.password.get_text())
        self.button.set_label(_("Signing in…") if self.busy else _("Sign in"))
        self.button.set_sensitive(ready and not self.busy)

    def _signed_in(self, member: Account) -> None:
        self.state.set(member)
        self.close()
        if self.on_signed_in is not None:
            self.on_signed_in(member)

    def _say(self, error: Exception) -> None:
        self.error.set_label(error_text(error))
        self.error.set_visible(True)

    def _submit(self) -> None:
        if self.busy or not self.button.get_sensitive():
            return
        login, password = self.login.get_text(), self.password.get_text()
        self.busy = True
        self.error.set_visible(False)
        self._update()

        def done(member, error) -> None:
            self.busy = False
            self.password.set_text("")
            self._update()
            if error is None:
                self._signed_in(member)
            elif isinstance(error, AccountError) and error.kind == "browser":
                self._browser(None)      # an email to confirm first: VNLF ID's own page does it
            else:
                self._say(error)

        background(lambda: self._sign_in(login, password, http=self.state.http), done)

    def _browser(self, provider: str | None) -> None:
        if self.cancel is not None:
            return
        cancel = self.cancel = threading.Event()
        self.error.set_visible(False)
        self._show(True)

        def open_url(url: str) -> None:
            GLib.idle_add(lambda: (open_uri(self, url), False)[1])

        def done(member, error) -> None:
            if self.cancel is cancel:
                self.cancel = None
            self._show(False)
            if error is None:
                self._signed_in(member)
            elif not cancel.is_set():
                self._say(error)

        background(lambda: self._browser_sign_in(provider, locale=locale(), open_url=open_url,
                                                 http=self.state.http, cancel=cancel), done)

    def _stop(self) -> None:
        if self.cancel is not None:
            self.cancel.set()


def ask_sign_in(parent: Gtk.Widget, state: AccountState, *,
                then: Callable[[Account], None] | None = None) -> SignInDialog:
    dialog = SignInDialog(state, on_signed_in=then)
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
        self.popover.connect("closed", lambda _popover: self._draw())   # the tooltip back
        self.connect("clicked", lambda _button: self._clicked())
        self.connect("destroy", lambda _button: self.popover.unparent())
        state.connect(lambda _account: self._draw())
        self._draw()

    def _draw(self) -> None:
        signed_in = self.state.account
        if signed_in is None:
            self.title.set_label(_("Sign in"))
            self.subtitle.set_label(_("Suggest apps, back up to the account"))
            self.set_tooltip_text(_("Sign in with your VNLF account"))
        else:
            self.title.set_label(signed_in.name or signed_in.email)
            self.subtitle.set_label(signed_in.email if signed_in.name else _("Signed in"))
            self.set_tooltip_text(_("Your VNLF account"))

    def _clicked(self) -> None:
        if self.state.account is None:
            ask_sign_in(self, self.state)
            return
        self.popover.set_child(self._account_box(self.state.account))
        # The popover is a child of this button: its buttons without a tooltip showed this one's, over Sign out.
        self.set_tooltip_text(None)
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
        page = Gtk.Button(label=_("Manage the account"))
        page.set_tooltip_text(_("Open %s in the web browser") % "id.vietnamlinuxfamily.net/account")
        page.connect("clicked", lambda _button: (self.popover.popdown(), open_uri(self, account.vnlf_url("/account"))))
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

        self.state.run(lambda signed_in: account.resend_email(signed_in, http=self.state.http, locale=locale()), done)
