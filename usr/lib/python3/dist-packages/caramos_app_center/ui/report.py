"""Report this app (owner 2026-12-12): the dialog that tells the CaramOS team about an app, from every app page ("Report
this app") and from the failures of an install, update or removal ("Report to the CaramOS team", the kind chosen and the
log attached). The person picks what is wrong, may write a note, and sees under "What will be sent" all of it: the app,
the versions, the edition, the language, the free space, and the log (scrubbed, app_reports.scrub), which a switch
leaves out. Nothing leaves before Send. The answer comes back to "Ask for an app" (ui/requests.py). The work without GTK
is in app_reports.py and app_logs.py.
"""

from __future__ import annotations

import datetime
from collections.abc import Callable, Iterable

from gi.repository import Adw, GLib, Gtk

from .. import app_reports
from ..account import AccountError
from ..app_reports import Draft, ReportStatus, ReportStore, Subject
from ..app_requests import RequestError
from ..i18n import _
from .common import background, boxed_list, label, secondary, source_label

LOG_HEIGHT = 220


def kind_text(kind: str) -> str:
    return {"install": _("Does not install, or an update or removal fails"),
            "broken": _("Installed but does not open or runs badly"),
            "wrong_info": _("Wrong information (description, licence, install source, pictures)"),
            "malware": _("Looks like malware or a scam"),
            "copyright": _("Breaks copyright, or content that does not belong"),
            "other": _("Something else")}.get(kind, kind)


# Subject.source as a source label (common.source_label) where one says the same.
_SAME_SOURCE = {"flatpak": "flathub", "apt": "ubuntu", "distro": "ubuntu", "caramos-repo": "caramos-package",
                "preinstalled": "caramos", "update-added": "caramos"}


def source_words(source: str) -> str:
    """How the app is installed, in "What will be sent": words, not the code the site gets (a recipe app showed
    "recipe", VM check 13/12)."""

    try:
        return source_label(_SAME_SOURCE.get(source, source))
    except KeyError:
        pass
    return {"app-center": _("CaramOS App Center"), "catalog": _("CaramOS App Center"),
            "other-repo": _("Another software archive"), "appimage": _("AppImage file"),
            "file": _("A .deb file"),
            "site": _("Not installed by the App Center"), "updates": _("Updates"), "unknown": "—"}.get(source, source)


def _edition(edition: str) -> str:
    return {"cinnamon": "Cinnamon", "xfce": "Xfce"}.get(edition, edition)


def _size(mb: int | None) -> str:
    if mb is None:
        return _("unknown")
    return f"{mb} MB" if mb < 1024 else f"{mb / 1024:.1f} GB"


def error_text(error: Exception) -> str:
    kind = error.kind if isinstance(error, RequestError) else "refused"
    if kind == "network":
        return _("Could not reach the apps site. Check the Internet connection and try again.")
    if kind == "rate-limited":
        return _("You sent many reports today. Try again tomorrow.")
    return _("The apps site did not take the report. Try again later.")


class ReportDialog(Adw.AlertDialog):
    """kind: chosen beforehand (a failure); action, error and lines: that failure's (None: what app_logs kept).
    on_send(draft, note, with_log) only on Send; on_help: Ask for help (Feedback & Help), for a failure."""

    def __init__(self, subject: Subject, *, on_send: Callable[[Draft, str, bool], None], kind: str = "",
                 action: str = "", error: str = "", lines: Iterable[str] | None = None, signed_in: bool = False,
                 on_help: Callable[[], None] | None = None, make=app_reports.make_draft) -> None:
        super().__init__(heading=_("Report %s") % subject.app_name,
                         body=_("Tell the CaramOS team what is wrong with this app. Only the team reads it; the answer "
                                "shows in Ask for an app."))
        try:
            self.set_prefer_wide_layout(True)
        except AttributeError:   # libadwaita older than 1.6
            pass
        self.subject = subject
        self.on_send = on_send
        self.failure = (kind, action, error, None if lines is None else list(lines))
        self.make = make
        self.draft: Draft | None = None
        self.kind = ""
        self.with_log = True

        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        kinds = boxed_list()
        self.checks: dict[str, Gtk.CheckButton] = {}
        group = None
        for name in app_reports.KINDS:
            check = Gtk.CheckButton(group=group, valign=Gtk.Align.CENTER)
            group = group or check
            check.connect("toggled", lambda button, k=name: button.get_active() and self.choose(k))
            row = Adw.ActionRow(title=GLib.markup_escape_text(kind_text(name)), activatable_widget=check)
            row.add_prefix(check)
            kinds.append(row)
            self.checks[name] = check
        box.append(label(_("What is wrong?"), "heading"))
        box.append(kinds)
        self.note = Adw.EntryRow(title=_("Note (optional): what you did, what you saw"))
        note = boxed_list()
        note.append(self.note)
        box.append(note)
        self.sent = boxed_list()
        box.append(self.sent)
        box.append(secondary(_("Kept in your VNLF account too: your other computers signed in to it show the answer.")
                             if signed_in else
                             _("Sent with a code made for this computer, never its name, so the answer comes back "
                               "here.")))
        self.set_extra_child(box)

        self.add_response("cancel", _("Cancel"))
        if on_help is not None:
            self.add_response("help", _("Ask for help"))
        self.add_response("send", _("Send"))
        self.set_response_appearance("send", Adw.ResponseAppearance.SUGGESTED)
        self.set_close_response("cancel")
        self.set_response_enabled("send", False)
        self.connect("response", self._answered, on_help)
        if kind in self.checks:
            self.checks[kind].set_active(True)   # choose(kind) through the signal
        else:
            self._draw_sent()

    def choose(self, kind: str) -> None:
        """The kind picked: what will be sent is made again (with the log for install and broken)."""

        failed_kind, action, error, lines = self.failure
        mine = kind == failed_kind
        self.kind = kind
        self.draft = self.make(self.subject, kind, action=action if mine else "", error=error if mine else "",
                               lines=lines if mine else None)
        self.set_response_enabled("send", True)
        self.set_default_response("send")
        self._draw_sent()

    def _draw_sent(self) -> None:
        self.sent.remove_all()
        expander = Adw.ExpanderRow(title=_("What will be sent"), use_markup=False)
        self.sent.append(expander)
        draft = self.draft
        if draft is None:
            expander.set_subtitle(_("Pick what is wrong first."))
            return
        self.expander = expander
        expander.set_subtitle(_("The app, the versions and the edition") if not draft.log else
                              _("The app, the versions, the edition and the log"))
        facts = [(_("App"), f"{draft.app_name} ({draft.app_id})"),
                 (_("Installed with"), source_words(draft.source) if draft.source else "—"),
                 (_("Problem"), kind_text(draft.kind))]
        if draft.error:
            facts.append((_("What the App Center said"), draft.error))
        facts += [("App Center", draft.app_center or "—"),
                  ("CaramOS", " ".join(part for part in (draft.caramos, _edition(draft.edition)) if part) or "—"),
                  (_("Language"), draft.language or "—"), (_("Free space"), _size(draft.free_disk_mb))]
        for title, value in facts:
            row = Adw.ActionRow(title=GLib.markup_escape_text(title), subtitle=GLib.markup_escape_text(value),
                                subtitle_selectable=True)
            row.add_css_class("property")
            expander.add_row(row)
        if draft.kind not in app_reports.ERROR_KINDS:
            return
        if not draft.log:
            expander.add_row(Adw.ActionRow(title=_("Log"), subtitle=_("None: the App Center has not installed or "
                                                                     "opened this app on this computer.")))
            return
        switch = Adw.SwitchRow(title=_("Send the log"), subtitle=GLib.markup_escape_text(self._log_about(draft)),
                               active=self.with_log)
        switch.connect("notify::active", lambda row, _spec: setattr(self, "with_log", row.get_active()))
        expander.add_row(switch)
        text = label(draft.log, "monospace", "details-text")
        text.set_selectable(True)
        text.set_wrap(False)
        scroller = Gtk.ScrolledWindow(child=text, min_content_height=min(LOG_HEIGHT, 18 * (draft.log.count("\n") + 1)),
                                      max_content_height=LOG_HEIGHT, propagate_natural_height=True)
        row = Gtk.ListBoxRow(activatable=False, child=scroller)
        row.add_css_class("text-row")
        expander.add_row(row)

    @staticmethod
    def _log_about(draft: Draft) -> str:
        if draft.kind == "broken":
            return _("What the app printed when the App Center last opened it, names and addresses taken out")
        if draft.log_when:
            when = datetime.datetime.fromtimestamp(draft.log_when).strftime("%d/%m/%Y %H:%M")
            return _("The App Center's last run for this app (%s), names and addresses taken out") % when
        return _("What the installer printed, names and addresses taken out")

    def _answered(self, _dialog, response: str, on_help) -> None:
        if response == "send" and self.draft is not None:
            self.on_send(self.draft, self.note.get_text(), self.with_log and bool(self.draft.log))
        elif response == "help" and on_help is not None:
            on_help()


class Reporter:
    """Opens the dialog and sends what it says, signed in with the account's token (ui/account.py AccountState.run)."""

    def __init__(self, *, account_state=None, on_toast: Callable[[str], None],
                 on_sent: Callable[[ReportStatus], None] = lambda report: None, send=app_reports.send,
                 make=app_reports.make_draft, device: Callable[[], str] = lambda: app_reports.device_id()) -> None:
        self.account_state = account_state
        self.on_toast = on_toast
        self.on_sent = on_sent
        self._send_report = send
        self.make = make
        self.device = device
        self.dialog: ReportDialog | None = None

    def open(self, parent: Gtk.Widget, subject: Subject, **failure) -> ReportDialog:
        member = self.account_state.account if self.account_state is not None else None
        self.dialog = ReportDialog(subject, on_send=self.send, signed_in=member is not None, make=self.make, **failure)
        self.dialog.present(parent)
        return self.dialog

    def send(self, draft: Draft, note: str, with_log: bool) -> None:
        def work(token: str = "") -> ReportStatus:
            return self._send_report(draft, note, device=self.device(), token=token, with_log=with_log)

        def done(report, error) -> None:
            if error is not None:
                self.on_toast(error_text(error))
                return
            store = ReportStore.load()
            store.add(report)
            try:
                store.save()
            except OSError:
                pass
            self.on_toast(_("Sent to the CaramOS team. The answer shows in Ask for an app."))
            self.on_sent(report)

        def signed_in(report, error) -> None:
            if isinstance(error, AccountError):   # the token could not be renewed: sent from this computer only
                background(work, done)
            else:
                done(report, error)

        if self.account_state is None or self.account_state.account is None:
            background(work, done)
        else:
            self.account_state.run(lambda member: work(member.token), signed_in)


def report_button(on_report: Callable[[], None]) -> Gtk.Button:
    """Report this app at the end of an app's page: quiet, the page's own buttons stay the ones that stand out."""

    button = Gtk.Button(label=_("Report this app"), halign=Gtk.Align.START, margin_top=12,
                        tooltip_text=_("Tell the CaramOS team what is wrong with this app"))
    button.add_css_class("flat")
    button.connect("clicked", lambda _button: on_report())
    return button
