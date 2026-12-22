"""Help others find (owner 2026-12-22): the apps and Windows programs other CaramOS users need, how many asked for each,
and a page for every one of them: the apps members suggested, and comments, where people write how they got it to work.
"You helped with" lists what the person suggested or wrote, with what came of it. The number of open requests is on the
sidebar.

Everything can be read signed out. Suggesting, commenting and reporting need the VNLF account (ui/account.py). What the
site answers is kept on the computer and shown at once (help_board.py); a page only waits the first time. The person's
own requests are in Ask for an app (ui/requests.py), and open their page here.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import replace

from gi.repository import Adw, GLib, Gtk

from .. import account, app_requests, help_board
from ..account import Account, AccountError
from ..app_requests import AppRequest, FoundApp, Store
from ..apps_api import ApiError
from ..help_board import Board, Comment, Helped, HelpBoard, HelpRequest
from ..i18n import _, ngettext, ui_language
from .account import AccountState, ask_sign_in, error_text as account_error_text, locale
from .common import (Preedit, background, boxed_list, clamp, label, open_uri, page_box, page_title, paragraph, scrolled,
                     secondary, section, themed_image)
from .detail import display_url
from .requests import comments_label, sentences
from .reviews import byline

ROWS = 20           # requests a list shows before "Show more"
TEXT_HEIGHT = 96


# --- Words ----------------------------------------------------------------------------------------------------------

def asks_text(count: int) -> str:
    return ngettext("%d ask", "%d asks", count) % count


def answer_text(request: HelpRequest | Helped) -> str:
    """What came of a request."""

    if request.state == "no_linux":
        return _("No Linux version yet")
    if request.state == "found":
        app = getattr(request, "app", None)
        return _("Found: %s") % app.name if app is not None else _("Found")
    return _("Being looked for")


def facts(request: HelpRequest, *, suggested: bool = True) -> str:
    """The second line of a request: its maker and file, what people use it for, the apps suggested so far."""

    parts = [request.vendor, request.file_name]
    if request.notes:
        parts.append(_("Used for: %s") % "; ".join(request.notes))
    if suggested and request.suggested:
        parts.append(_("Suggested: %s") % ", ".join(s.app.name for s in request.suggested))
    return sentences([part for part in parts if part])


def error_text(error: Exception) -> str:
    """Why something the person did was not taken."""

    if isinstance(error, AccountError) and error.kind == "rate-limited":
        return _("That is a lot at once. Try again in a while.")
    if isinstance(error, AccountError) and str(error).startswith("HTTP 409"):
        return _("You have just said that.")
    if isinstance(error, AccountError) and error.kind != "refused":
        return account_error_text(error)
    return _("The apps site did not take it. Try again later.")


def comment_markup(text: str) -> str:
    return "".join(f'<a href="{GLib.markup_escape_text(url)}">{GLib.markup_escape_text(words)}</a>' if url
                   else GLib.markup_escape_text(words) for words, url in help_board.link_parts(text))


def _clear(box: Gtk.Box) -> None:
    while (child := box.get_first_child()) is not None:
        box.remove(child)


# --- The section ----------------------------------------------------------------------------------------------------

class HelpView(Gtk.Box):
    def __init__(self, board: HelpBoard, *, account_state: AccountState, search_apps: Callable[[str], list],
                 on_install: Callable[[str], None], on_count: Callable[[int], None], on_toast: Callable[[str], None],
                 on_store: Callable[[], None] = lambda: None, on_back: Callable[[str], None] = lambda _section: None,
                 store_path=None) -> None:
        """search_apps(words): the apps site's apps, to suggest one. on_install(link): open an install link in the App
        Center. on_count(n): how many requests wait, for the sidebar. on_store(): the person saw or wrote comments on
        a request of their own (Ask for an app shows them). on_back(section): the page of a request opened from another
        section was closed."""

        super().__init__(orientation=Gtk.Orientation.VERTICAL)
        self.board = board
        self.account_state = account_state
        self.search_apps = search_apps
        self.on_install = on_install
        self.on_count = on_count
        self.on_toast = on_toast
        self.on_store = on_store
        self.on_back = on_back
        self.store_path = store_path
        self.list: Board | None = board.kept_board()
        self.list_error: Exception | None = None
        self.loading = False
        self.helped: tuple[Helped, ...] | None = None
        self.helped_error: Exception | None = None
        self.me = ""              # the person's key in the comments, "" signed out or not known yet
        self.loading_helped = False
        self.shown = {"app": ROWS, "windows": ROWS}
        self.page: RequestPage | None = None
        self.back = ""            # the section the open page goes back to

        self.modes = Gtk.Box(spacing=4)
        self.mode_buttons: dict[str, Gtk.ToggleButton] = {}
        group = None
        for name, text in (("open", _("Still needed")), ("helped", _("You helped with"))):
            button = Gtk.ToggleButton(label=text, group=group, active=name == "open")
            button.add_css_class("flat")
            group = group or button
            button.connect("toggled", lambda b: b.get_active() and self._mode_changed())
            self.mode_buttons[name] = button
            self.modes.append(button)
        self.body = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=24)
        page = page_box()
        page.append(self.modes)
        page.append(self.body)
        view = Adw.ToolbarView(content=scrolled(clamp(page)))
        view.add_top_bar(Adw.HeaderBar())
        self.pages = Adw.NavigationView(vexpand=True)
        self.pages.add(Adw.NavigationPage(title=_("Help others find"), tag="list", child=view))
        self.pages.connect("popped", self._popped)
        self.append(self.pages)
        account_state.connect(self._account_changed)
        self._draw()

    # What the site says -----------------------------------------------------------------------

    def refresh(self) -> None:
        """Each time the section opens: the list again when it is older than BOARD_FRESH."""

        self._load(help_board.BOARD_FRESH)
        self._load_helped()
        if self.page is not None:
            self.page.refresh()

    def _load(self, seconds: int) -> None:
        if self.loading or (self.list is not None and self.list_error is None and self.board.board_is_fresh(seconds)):
            self._counted()
            return
        self.loading = True
        self._draw()

        def done(board, error) -> None:
            self.loading = False
            self.list_error = error
            if error is None:
                self.list = board
            self._counted()
            self._draw()

        background(self.board.read_board, done)

    def _load_helped(self) -> None:
        if self.account_state.account is None or self.loading_helped:
            return
        self.loading_helped = True

        def done(result, error) -> None:
            self.loading_helped = False
            self.helped_error = error
            if error is None and self.account_state.account is not None:
                self.me, self.helped = result
                if self.page is not None:
                    self.page.draw_comments()
            if self.mode == "helped":
                self._draw()

        self.account_state.run(self.board.helped, done)

    def _account_changed(self, _member: Account | None) -> None:
        self.helped, self.helped_error, self.me = None, None, ""
        if self.get_mapped():
            self._load_helped()
        if self.page is not None:
            self.page.account_changed()
        self._draw()

    def mine(self) -> set[str]:
        return {r.id for r in Store.load(self.store_path).requests}

    def _counted(self) -> None:
        if self.list is not None:
            self.on_count(len(self.list.for_others(self.mine())))

    # The list --------------------------------------------------------------------------------

    @property
    def mode(self) -> str:
        return "helped" if self.mode_buttons["helped"].get_active() else "open"

    def _mode_changed(self) -> None:
        if self.mode == "helped":
            self._load_helped()
        self._draw()

    def _draw(self) -> None:
        _clear(self.body)
        if self.mode == "helped":
            self._draw_helped()
        else:
            self._draw_open()

    def _draw_open(self) -> None:
        if self.list is None:
            text = _("Could not read the list from the apps site. Try again later.") if self.list_error is not None \
                else _("Asking the apps site…")
            self.body.append(secondary(text))
            self.body.append(_help_page_list())
            return
        others = self.list.for_others(self.mine())
        self.body.append(paragraph(label(
            _("CaramOS users need these and could not install them yet. Open one to suggest an app that works, or to "
              "write how you got it running.") if others else
            _("Nobody is waiting for an app right now. Thank you all!"))))
        self._append_list(_("Apps people are looking for"), "app", others)
        self._append_list(_("Windows programs that need a replacement"), "windows", others)
        if self.list.answered:
            answered = boxed_list()
            for request in self.list.answered[:ROWS // 2]:
                answered.append(self._row(request, answer_text(request)))
            answered.connect("row-activated", lambda _list, row: self.open(row.request))
            self.body.append(section(_("Recently answered"), answered))
        self.body.append(_help_page_list())

    def _append_list(self, title: str, kind: str, requests: tuple[HelpRequest, ...]) -> None:
        listed = [r for r in requests if r.kind == kind]
        if not listed:
            return
        listbox = boxed_list()
        for request in listed[:self.shown[kind]]:
            listbox.append(self._row(request, asks_text(request.asks)))
        listbox.connect("row-activated", lambda _list, row: self.open(row.request))
        group = section(title, listbox, hint=str(len(listed)))
        if len(listed) > self.shown[kind]:
            more = Gtk.Button(label=_("Show more"), halign=Gtk.Align.START, margin_top=8)
            more.add_css_class("flat")
            more.connect("clicked", lambda _button: self._show_more(kind))
            group.append(more)
        self.body.append(group)

    def _show_more(self, kind: str) -> None:
        self.shown[kind] += ROWS * 2
        self._draw()

    @staticmethod
    def _row(request: HelpRequest, right: str) -> Adw.ActionRow:
        row = Adw.ActionRow(title=GLib.markup_escape_text(request.name),
                            subtitle=GLib.markup_escape_text(facts(request)), subtitle_lines=2, activatable=True)
        row.request = request
        if request.comments:
            comments = comments_label(request.comments)
            comments.set_margin_end(6)
            row.add_suffix(comments)
        words = secondary(right, wrap=False)
        words.set_valign(Gtk.Align.CENTER)
        row.add_suffix(words)
        row.add_suffix(Gtk.Image(icon_name="go-next-symbolic", valign=Gtk.Align.CENTER))
        return row

    def _draw_helped(self) -> None:
        if self.account_state.account is None:
            self.body.append(paragraph(label(_("Sign in with your VNLF account to see the apps you helped others "
                                               "find."))))
            self.body.append(self._sign_in_button(_("Sign in")))
            return
        if self.helped is None:
            self.body.append(secondary(error_text(self.helped_error) if self.helped_error is not None
                                       else _("Asking the apps site…")))
            return
        if not self.helped:
            self.body.append(paragraph(label(_("You have not helped anyone yet. Suggest an app or write a comment, and "
                                               "the request shows here with what came of it."))))
            return
        listbox = boxed_list()
        for helped in self.helped:
            said = []
            if helped.suggested:
                said.append(_("You suggested %s") % ", ".join(helped.suggested))
            if helped.comments:
                said.append(ngettext("You wrote %d comment", "You wrote %d comments", helped.comments)
                            % helped.comments)
            row = Adw.ActionRow(title=GLib.markup_escape_text(helped.name),
                                subtitle=GLib.markup_escape_text(sentences(said)), subtitle_lines=2, activatable=True)
            row.request = self._known(helped)
            state = secondary(answer_text(helped), wrap=False)
            state.set_valign(Gtk.Align.CENTER)
            if helped.state == "found":
                state.remove_css_class("dim-label")
                state.add_css_class("success")
            row.add_suffix(state)
            row.add_suffix(Gtk.Image(icon_name="go-next-symbolic", valign=Gtk.Align.CENTER))
            listbox.append(row)
        listbox.connect("row-activated", lambda _list, row: self.open(row.request))
        self.body.append(listbox)

    def _sign_in_button(self, text: str) -> Gtk.Button:
        button = Gtk.Button(label=text, halign=Gtk.Align.START)
        button.add_css_class("suggested-action")
        button.connect("clicked", lambda _button: ask_sign_in(self, self.account_state))
        return button

    # A request's page ------------------------------------------------------------------------

    def _known(self, request: Helped | AppRequest) -> HelpRequest:
        """The request as the list has it; answered long ago, only what the other list says."""

        found = self.list.find(request.id) if self.list is not None else None
        if found is not None:
            return found
        state = request.state if request.state in help_board.STATES else "searching"
        return HelpRequest(id=request.id, name=request.name, kind=getattr(request, "kind", "app"), state=state, asks=0,
                           app=getattr(request, "app", None))

    def open_own(self, request: AppRequest) -> None:
        """From Ask for an app: the page of one of the person's own requests; Back goes there."""

        self.open(self._known(request), back="requests")

    def open(self, request: HelpRequest, *, back: str = "") -> None:
        self.show_list()
        self.back = back
        self.page = RequestPage(self, request)
        self.pages.push(self.page)
        self.page.refresh()

    def show_list(self) -> None:
        self.back = ""
        self.pages.pop_to_tag("list")

    def _popped(self, _view, page: Adw.NavigationPage) -> None:
        if page is not self.page:
            return
        self.page = None
        back, self.back = self.back, ""
        self._load(help_board.BOARD_FRESH)
        self._draw()
        if back:
            self.on_back(back)

    def changed(self, request: HelpRequest) -> None:
        """The page changed its request (a suggestion, a comment): the list shows it until it is read again."""

        if self.list is None:
            return
        swap = lambda rows: tuple(request if r.id == request.id else r for r in rows)   # noqa: E731
        self.list = Board(swap(self.list.searching), swap(self.list.answered))
        self.helped = None
        self._load_helped()

    def saw_comments(self, request: HelpRequest, count: int) -> None:
        store = Store.load(self.store_path)
        if store.saw_comments(request.id, count):
            try:
                store.save()
            except OSError:
                return
            self.on_store()


def _help_page_list() -> Gtk.ListBox:
    """The site's Community help page, in the web browser."""

    listbox = boxed_list()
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
    listbox.append(row)
    listbox.connect("row-activated", lambda widget, _row: open_uri(widget, app_requests.HELP_PAGE))
    return listbox


class RequestPage(Adw.NavigationPage):
    """One request: who needs it, the suggested apps, the comments and the box to write one."""

    def __init__(self, view: HelpView, request: HelpRequest) -> None:
        super().__init__(title=request.name)
        self.view = view
        self.request = request
        self.comments: tuple[Comment, ...] | None = view.board.kept_comments(request.id)
        self.comments_error: Exception | None = None
        self.loading = False
        self.busy = False
        self.reported: set[str] = set()

        self.top = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        self.apps = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        self.said = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        self.error = secondary("", "error")
        self.error.remove_css_class("dim-label")
        self.error.set_visible(False)
        self.text = Gtk.TextView(wrap_mode=Gtk.WrapMode.WORD_CHAR, accepts_tab=False, top_margin=8, bottom_margin=8,
                                 left_margin=10, right_margin=10)
        self.text.update_property([Gtk.AccessibleProperty.LABEL], [_("Write a comment")])
        self.text.get_buffer().connect("changed", lambda _buffer: self._update())
        frame = Gtk.ScrolledWindow(child=self.text, min_content_height=TEXT_HEIGHT, max_content_height=TEXT_HEIGHT * 3,
                                   propagate_natural_height=True, hscrollbar_policy=Gtk.PolicyType.NEVER)
        self.send = Gtk.Button(halign=Gtk.Align.START)
        self.send.add_css_class("suggested-action")
        self.send.connect("clicked", lambda _button: self._send())
        self.writer = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        self.writer.append(label(_("Write a comment")))
        self.writer.append(Gtk.Frame(child=frame))
        self.writer.append(secondary(_("Everyone can read it, with the name of your VNLF account.")))
        self.writer.append(self.send)
        self.sign_in = view._sign_in_button(_("Sign in to write a comment"))

        page = page_box()
        for widget in (self.top, self.apps, self.said, self.error, self.writer, self.sign_in):
            page.append(widget)
        content = Adw.ToolbarView(content=scrolled(clamp(page)))
        content.add_top_bar(Adw.HeaderBar())
        self.set_child(content)
        self._draw_top()
        self._draw_apps()
        self.draw_comments()
        self.account_changed()

    # The request and its apps ---------------------------------------------------------------

    def _draw_top(self) -> None:
        _clear(self.top)
        request = self.request
        self.top.append(page_title(request.name))
        about = facts(request, suggested=False)
        if about:
            self.top.append(secondary(about))
        if request.asks:
            self.top.append(secondary(asks_text(request.asks)))
        if request.state == "searching":
            return
        answer = Gtk.Box(spacing=12, margin_top=6)
        words = label(answer_text(request))
        if request.state == "found":
            words.add_css_class("success")
        words.set_valign(Gtk.Align.CENTER)
        answer.append(words)
        if request.app is not None:
            answer.append(self._see(request.app))
        self.top.append(answer)

    def _see(self, app: FoundApp) -> Gtk.Button:
        """The app's page: in the App Center when it installs the app, else on the apps site."""

        button = Gtk.Button(label=_("See the app"), valign=Gtk.Align.CENTER)
        button.set_tooltip_text(_("Open the page of %s") % app.name)
        button.connect("clicked", lambda _button: self.view.on_install(app.link) if app.link
                       else open_uri(self, app.url))
        return button

    def _draw_apps(self) -> None:
        _clear(self.apps)
        request = self.request
        listbox = boxed_list()
        for suggested in request.suggested:
            row = Adw.ActionRow(title=GLib.markup_escape_text(suggested.app.name))
            if suggested.votes > 1:
                votes = secondary(ngettext("%d vote", "%d votes", suggested.votes) % suggested.votes, wrap=False)
                votes.set_valign(Gtk.Align.CENTER)
                row.add_suffix(votes)
            row.add_suffix(self._see(suggested.app))
            listbox.append(row)
        # An app request a moderator answered takes no more suggestions (the site refuses them).
        takes = request.state == "searching" or request.kind == "windows"
        if not request.suggested and not takes:
            return
        about = "" if request.suggested else \
            _("Which app is %s on Linux, or does the same job?") % request.name
        content: Gtk.Widget = listbox
        if not request.suggested:
            content = Gtk.Box()
        group = section(_("Suggested apps"), content, description=about)
        if takes:
            button = Gtk.Button(label=_("Suggest an app"), halign=Gtk.Align.START, margin_top=8)
            button.connect("clicked", lambda _button: self._suggest())
            group.append(button)
        self.apps.append(group)

    def _suggest(self) -> None:
        state = self.view.account_state
        if state.account is None:
            ask_sign_in(self, state, then=lambda _account: self._suggest())
            return
        SuggestDialog(state, self.request, search=self.view.search_apps, on_sent=self._suggested).present(self)

    def _suggested(self, app: FoundApp) -> None:
        self.view.on_toast(_("Suggested %(app)s for %(request)s. Thank you!")
                           % {"app": app.name, "request": self.request.name})
        self.request = help_board.with_suggestion(self.request, app)
        self._draw_apps()
        if (member := self.view.account_state.account) is not None:
            self.view.board.helped_changed(member)
        self.view.changed(self.request)

    # The comments ---------------------------------------------------------------------------

    def refresh(self) -> None:
        """The comments again, when the computer's copy is older than THREAD_FRESH."""

        if self.loading or self.busy:
            return
        if self.comments is not None and self.view.board.comments_are_fresh(self.request.id):
            self.view.saw_comments(self.request, len(self.comments))
            return
        self.loading = True
        request_id = self.request.id

        def done(comments, error) -> None:
            self.loading = False
            self.comments_error = error
            if error is None:
                self._took(comments)
            self.draw_comments()

        background(lambda: self.view.board.read_comments(request_id), done)

    def _took(self, comments: tuple[Comment, ...]) -> None:
        self.comments = comments
        self.view.saw_comments(self.request, len(comments))

    def draw_comments(self) -> None:
        _clear(self.said)
        if self.comments is None:
            text = _("Could not read the comments. Check the Internet connection and try again.") \
                if self.comments_error is not None else _("Loading comments…")
            self.said.append(section(_("Comments"), Gtk.Box(), description=text))
            return
        if not self.comments:
            self.said.append(section(_("Comments"), Gtk.Box(), description=_(
                "Nobody has written yet. If you got it working, tell the others how.")))
            return
        listbox = boxed_list()
        for comment in self.comments:
            listbox.append(self._row(comment))
        caution = _("Members wrote the commands below; the CaramOS team has not checked them. Run one only if you know "
                    "what it does.") if help_board.has_commands(self.comments) else ""
        self.said.append(section(_("Comments"), listbox, hint=str(len(self.comments)), description=caution))

    def _row(self, comment: Comment) -> Gtk.ListBoxRow:
        row = Gtk.ListBoxRow(activatable=False)
        row.add_css_class("text-row")
        row.comment = comment
        mine = bool(self.view.me) and comment.by == self.view.me
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        who = byline(comment.author, comment.created)
        if mine:
            who += _(" (you)")
        elif comment.team:
            who = _("%s, moderator") % who
        head = Gtk.Box(spacing=8)
        name = secondary(who, lines=1)
        name.set_hexpand(True)
        head.append(name)
        if self.view.account_state.account is not None:
            head.append(self._action(comment, mine))
        box.append(head)
        text = label("", "paragraph")
        text.set_markup(comment_markup(comment.text))
        text.set_selectable(True)
        text.connect("activate-link", lambda widget, url: open_uri(widget, url) or True)
        box.append(text)
        row.set_child(box)
        return row

    def _action(self, comment: Comment, mine: bool) -> Gtk.Widget:
        if comment.id in self.reported:
            return secondary(_("Reported"), wrap=False)
        button = Gtk.Button(label=_("Delete") if mine else _("Report comment"), valign=Gtk.Align.CENTER,
                            tooltip_text=None if mine else _("Tell the moderators this comment does not belong here"))
        button.add_css_class("flat")
        button.connect("clicked", lambda _button: self._delete(comment) if mine else self._report(comment))
        return button

    # Writing --------------------------------------------------------------------------------

    def account_changed(self) -> None:
        signed_in = self.view.account_state.account is not None
        self.writer.set_visible(signed_in)
        self.sign_in.set_visible(not signed_in)
        self.draw_comments()
        self._update()

    def written(self) -> str:
        buffer = self.text.get_buffer()
        return buffer.get_text(buffer.get_start_iter(), buffer.get_end_iter(), False)

    def _update(self) -> None:
        self.send.set_label(_("Sending…") if self.busy else _("Send"))
        self.send.set_sensitive(not self.busy and help_board.comment_ok(self.written()))

    def _do(self, work: Callable[[Account], object], then: Callable[[object], None]) -> None:
        if self.busy:
            return
        self.busy = True
        self.error.set_visible(False)
        self._update()

        def done(result, error) -> None:
            self.busy = False
            if error is None:
                then(result)
            else:
                self.error.set_label(error_text(error))
                self.error.set_visible(True)
            self._update()

        self.view.account_state.run(work, done)

    def _changed(self, comments: tuple[Comment, ...]) -> None:
        self._took(comments)
        self.request = replace(self.request, comments=len(comments))
        self.view.changed(self.request)
        self.draw_comments()

    def _send(self) -> None:
        text = self.written()
        if not help_board.comment_ok(text):
            return

        def sent(comments) -> None:
            self.text.get_buffer().set_text("")
            # The newest comment is the person's: from now on theirs are known, even before "You helped with" was read.
            if comments and not self.view.me:
                self.view.me = comments[-1].by
            self.view.account_state.confirmed()
            self._changed(comments)

        self._do(lambda member: self.view.board.comment(member, self.request.id, text), sent)

    def _delete(self, comment: Comment) -> None:
        self._ask(_("Delete your comment?"), _("It goes away for good."), _("Delete"), lambda: self._do(
            lambda member: self.view.board.delete(member, self.request.id, comment.id), self._changed))

    def _ask(self, heading: str, body: str, yes: str, then: Callable[[], None]) -> None:
        dialog = Adw.AlertDialog(heading=heading, body=body)
        dialog.add_response("cancel", _("Cancel"))
        dialog.add_response("yes", yes)
        dialog.set_response_appearance("yes", Adw.ResponseAppearance.DESTRUCTIVE)
        dialog.set_close_response("cancel")
        dialog.connect("response", lambda _dialog, response: then() if response == "yes" else None)
        dialog.present(self)

    def _report(self, comment: Comment) -> None:
        def reported(_result) -> None:
            self.reported.add(comment.id)
            self.draw_comments()
            self.view.on_toast(_("Reported. Thank you!"))

        self._ask(_("Report this comment?"), _("Report advertising, insults, or commands that harm the computer. A "
                                               "moderator reads it."), _("Report comment"),
                  lambda: self._do(lambda member: self.view.board.report(member, comment.id), reported))


class SuggestDialog(Adw.Dialog):
    """Pick the site's app that answers someone's request; the site keeps the suggestion for its moderators."""

    SEARCH_DELAY = 300   # ms after the last key

    def __init__(self, state: AccountState, request: HelpRequest, *, search: Callable[[str], list],
                 on_sent: Callable[[FoundApp], None]) -> None:
        super().__init__(title=_("Suggest an app for %s") % request.name, content_width=520, content_height=560)
        self.state = state
        self.request = request
        self._search = search
        self.on_sent = on_sent
        self.sending = False
        self._typed = 0
        self._timer = 0

        intro = secondary(_("Which app is the Linux version of %s, or a Linux app that does its job? Pick one of the "
                            "apps site's apps.") % request.name)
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
        if request.notes:
            box.append(secondary(_("What they use it for: %s") % "; ".join(request.notes)))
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
                self.on_sent(FoundApp(app.slug, app.name, app.app_center_id or app.flatpak_id))
                return
            self._say(account_error_text(error), error=True)
            unverified = isinstance(error, account.AccountError) and error.kind == "unverified"
            self.resend.set_visible(unverified)
            if isinstance(error, account.AccountError) and error.kind == "expired":
                self.close()

        self.state.run(lambda signed_in: account.suggest(signed_in, self.request.id, app.slug, http=self.state.http),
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
