"""Reviews on an app's page (owner 2026-12-14): the stars at the top, and the Reviews section with what people wrote
on the VNLF apps site, their replies and "Helpful"; writing, changing and deleting the own review, replying, and
reporting a review to the CaramOS team. The work without GTK is in reviews.py.

Nothing is asked before it is needed (owner 13/12): the section asks the site for its first page only once it is
scrolled into view, then a page more at each "More reviews". The stars at the top of a catalog app's page come from the
site's list of apps that Find apps already has. Writing a review is offered only for an app installed on the computer;
signed out, the buttons that need the account open the sign-in dialog and go on once signed in. A failure is a quiet
line in the section, never a dialog or a crash.
"""

from __future__ import annotations

import math
import weakref
from collections.abc import Callable
from dataclasses import replace

from gi.repository import Adw, GLib, Gtk

from .. import app_reports, reviews
from ..account import Account, AccountError
from ..i18n import _, ngettext, prefers_vietnamese, ui_language
from ..reviews import Review, ReviewPage
from .account import AccountState, ask_sign_in, error_text as account_error_text
from .common import background, boxed_list, label, secondary, section

STAR_SIZE = 16
DIALOG_WIDTH = 480
TEXT_HEIGHT = 140
CHECK_DELAY = 80   # ms after a scroll before the section looks whether it is on screen


# --- Words ----------------------------------------------------------------------------------------------------------

def number(value: float) -> str:
    """4.5 as people here write it: 4,5 in Vietnamese."""

    text = f"{value:.1f}"
    return text.replace(".", ",") if prefers_vietnamese() else text


def rating_words(average: float | None, count: int) -> str:
    """"4,5 out of 5, from 3 reviews." / "No reviews yet."."""

    if average is None or count <= 0:
        return _("No reviews yet.")
    value = number(average)
    return ngettext("%(rating)s out of 5, from %(count)d review.", "%(rating)s out of 5, from %(count)d reviews.",
                    count) % {"rating": value, "count": count}


def star_words(rating: int) -> str:
    return {1: _("Bad"), 2: _("Not good"), 3: _("Okay"), 4: _("Good"), 5: _("Very good")}.get(rating, "")


def reason_words() -> dict[str, str]:
    return {"spam": _("Advertising or spam"), "abuse": _("Insults or abuse"),
            "misleading": _("Not true, misleading"), "other": _("Something else")}


def error_text(error: Exception) -> str:
    """A failure, said quietly in the section or the dialog."""

    kind = error.kind if isinstance(error, AccountError) else "refused"
    if kind == "network":
        return _("Could not reach the apps site. Check the Internet connection and try again.")
    if kind == "exists":
        return _("You have already reviewed this app. You can change that review.")
    if kind == "not-found":
        return _("That review is no longer on the apps site.")
    if kind in ("expired", "unverified", "rate-limited"):
        return account_error_text(error)
    return _("The apps site did not take it. Try again later.")


def hidden(widget: Gtk.Widget) -> Gtk.Widget:
    widget.set_visible(False)
    return widget


def byline(author: str, created: str) -> str:
    when = reviews.day(created, "en" if ui_language() == "en" else "vi")
    author = author or _("A member")
    return f"{author}, {when}" if when else author


# --- Stars ----------------------------------------------------------------------------------------------------------

def _star_path(cr, size: float) -> None:
    """A five-pointed star filling a size x size square."""

    middle, outer = size / 2, size / 2
    inner = outer * 0.45
    for point in range(10):
        radius = outer if point % 2 == 0 else inner
        angle = -math.pi / 2 + point * math.pi / 5
        x, y = middle + radius * math.cos(angle), middle + 0.06 * size + radius * math.sin(angle)
        cr.line_to(x, y) if point else cr.move_to(x, y)
    cr.close_path()


class Star(Gtk.DrawingArea):
    """One star, drawn rather than taken from the icon theme: some themes (Tela, the Xfce edition's) draw
    starred-symbolic and non-starred-symbolic the same, as an outline, so a rating could not be read. fill: 1 full,
    0.5 half, 0 empty (an outline, dimmer), in the text colour."""

    def __init__(self, fill: float = 1.0, size: int = STAR_SIZE) -> None:
        super().__init__(content_width=size, content_height=size, valign=Gtk.Align.CENTER)
        self.fill = fill
        self.set_draw_func(self._draw)

    def set_fill(self, fill: float) -> None:
        self.fill = fill
        self.queue_draw()

    def _draw(self, _area, cr, width: int, height: int) -> None:
        color = self.get_color()
        size = min(width, height)
        cr.translate((width - size) / 2, (height - size) / 2)
        _star_path(cr, size)
        cr.set_source_rgba(color.red, color.green, color.blue, color.alpha * 0.55)
        cr.set_line_width(max(1.0, size / 14))
        cr.set_line_join(1)   # round
        if self.fill <= 0:
            cr.stroke()
            return
        cr.stroke_preserve()
        cr.clip()
        cr.rectangle(0, 0, size * self.fill, size)
        cr.set_source_rgba(color.red, color.green, color.blue, color.alpha)
        cr.fill()


class Stars(Gtk.Box):
    """Five stars for a rating: full, half and empty, in the text colour (DESIGN.md: one accent, and it is green)."""

    def __init__(self, rating: float | None = None, size: int = STAR_SIZE) -> None:
        super().__init__(spacing=2, valign=Gtk.Align.CENTER)
        self.size = size
        self.set_rating(rating)

    def set_rating(self, rating: float | None) -> None:
        child = self.get_first_child()
        while child is not None:
            self.remove(child)
            child = self.get_first_child()
        full, half, empty = reviews.stars(rating)
        for fill in [1.0] * full + [0.5] * half + [0.0] * empty:
            self.append(Star(fill, self.size))
        self.update_property([Gtk.AccessibleProperty.LABEL],
                             [_("%s out of 5 stars") % number(rating) if rating else _("No stars")])

    def fills(self) -> list[float]:
        """The stars as drawn (for the tests)."""

        stars, child = [], self.get_first_child()
        while child is not None:
            stars.append(child.fill)
            child = child.get_next_sibling()
        return stars


class RatingLine(Gtk.Box):
    """Near the top of an app's page: the stars and "4,5 out of 5, from 3 reviews.". Hidden while there is nothing to
    say (a catalog app until its page on the site is known, an app the site does not have)."""

    def __init__(self) -> None:
        super().__init__(spacing=8, visible=False)
        self.stars = Stars()
        self.words = secondary("", wrap=True)
        self.append(self.stars)
        self.append(self.words)

    def show(self, average: float | None, count: int) -> None:
        self.stars.set_rating(average if count > 0 else None)
        self.stars.set_visible(count > 0)
        self.words.set_label(rating_words(average, count))
        self.set_visible(True)


# --- The section ----------------------------------------------------------------------------------------------------

def _on_screen(widget: Gtk.Widget) -> bool:
    """Whether some of widget is inside the page's scrolled window now."""

    if not widget.get_mapped():
        return False
    scroller = widget.get_ancestor(Gtk.ScrolledWindow)
    if scroller is None:
        return True
    ok, bounds = widget.compute_bounds(scroller)
    if not ok:
        return False
    return bounds.get_y() < scroller.get_height() and bounds.get_y() + max(1.0, bounds.get_height()) > 0


class ReviewsSection(Gtk.Box):
    """The Reviews section of one app. key: the site's slug for it; None for a catalog app whose page on the site is
    still being looked for (find(done) runs then, in a thread, and gives the slug or ""). installed(): whether the app
    is installed on the computer now. subject: the app for a report (app_reports.Subject)."""

    def __init__(self, hub: ReviewsHub, *, key: str | None, installed: Callable[[], bool], subject,
                 rating: RatingLine | None = None, find: Callable[[], str] | None = None) -> None:
        super().__init__(orientation=Gtk.Orientation.VERTICAL, visible=key is not None and key != "")
        self.hub = hub
        self.key = key
        self.installed = installed
        self.subject = subject
        self.rating = rating
        self.sort = "newest"
        self.page: ReviewPage | None = None
        self.shown: list[Review] = []
        self.loading = False
        self.loaded = False   # the first page was asked for
        self._asked = 0       # numbers the requests: only the newest answer is drawn
        self._gone = False
        self._watch: list[tuple[Gtk.Adjustment, int]] = []
        self._checking = 0    # the timer of _check_soon

        self.body = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        head = Gtk.Box(spacing=12)
        self.sorts = Gtk.Box(spacing=4, valign=Gtk.Align.CENTER)
        self.sort_buttons: dict[str, Gtk.ToggleButton] = {}
        group = None
        for name, text in (("newest", _("Newest")), ("helpful", _("Most helpful"))):
            button = Gtk.ToggleButton(label=text, group=group, active=name == "newest")
            button.add_css_class("flat")
            group = group or button
            button.connect("toggled", lambda b, n=name: b.get_active() and self.set_sort(n))
            self.sort_buttons[name] = button
            self.sorts.append(button)
        head.append(self.sorts)
        head.append(Gtk.Box(hexpand=True))
        self.write_button = Gtk.Button(valign=Gtk.Align.CENTER, visible=False)
        self.write_button.add_css_class("tinted")
        self.write_button.connect("clicked", lambda _button: self._write())
        head.append(self.write_button)
        self.body.append(head)
        self.note = hidden(secondary(""))
        self.body.append(self.note)
        self.error = hidden(secondary(""))
        self.error.add_css_class("error")
        self.body.append(self.error)
        self.list = boxed_list()
        self.list.set_visible(False)
        self.body.append(self.list)
        # Words only while loading: a spinning Gtk.Spinner kept the main loop's idle callbacks (the answers) waiting in
        # the headless tests.
        self.status = Gtk.Box(spacing=12, visible=True)
        self.status_text = secondary(_("Loading reviews…"))
        self.status_text.set_valign(Gtk.Align.CENTER)
        self.status_text.set_max_width_chars(70)   # one line beside Try again where it fits, not a narrow column
        self.retry = Gtk.Button(label=_("Try again"), visible=False, valign=Gtk.Align.CENTER)
        self.retry.connect("clicked", lambda _button: self.reload())
        for widget in (self.status_text, self.retry):
            self.status.append(widget)
        self.body.append(self.status)
        self.more = Gtk.Button(label=_("More reviews"), halign=Gtk.Align.START, visible=False)
        self.more.add_css_class("flat")
        self.more.connect("clicked", lambda _button: self._load(self.page.page + 1 if self.page else 1))
        self.body.append(self.more)
        self.append(section(_("Reviews"), self.body))

        self.connect("map", self._mapped)
        self.connect("unmap", self._unmapped)
        self.connect("destroy", lambda _widget: setattr(self, "_gone", True))
        hub.sections.add(self)
        if key is None and find is not None:
            self._find(find)

    # Lazy loading -------------------------------------------------------------------------------------------------

    def _find(self, find: Callable[[], str]) -> None:
        def found(slug, error) -> None:
            if self._gone:
                return
            self.key = slug if error is None and slug else ""
            self.set_visible(bool(self.key))
            if self.get_mapped():
                self._mapped(self)

        background(find, found, pool=self.hub.pool)

    def _mapped(self, _widget) -> None:
        if self.loaded or not self.key:
            return
        scroller = self.get_ancestor(Gtk.ScrolledWindow)
        if scroller is not None and not self._watch:
            adjustment = scroller.get_vadjustment()
            for signal in ("value-changed", "changed"):
                self._watch.append((adjustment, adjustment.connect(signal, lambda *_args: self._check_soon())))
        self._check_soon()

    def _unmapped(self, _widget) -> None:
        self._stop_watching()

    def _stop_watching(self) -> None:
        for source, handler in self._watch:
            source.disconnect(handler)
        self._watch = []

    def _check_soon(self) -> None:
        """_check once the page has moved its parts to where the scroll put them (a scroll signal comes before)."""

        if self._checking:
            return

        def check() -> bool:
            self._checking = 0
            self._check()
            return False

        self._checking = GLib.timeout_add(CHECK_DELAY, check)

    def _check(self) -> None:
        if not self.loaded and self.key and not self._gone and _on_screen(self):
            self._stop_watching()
            self.reload()

    # Loading ------------------------------------------------------------------------------------------------------

    def reload(self) -> None:
        """The first page again (sort changed, the account changed, after a change of the person's)."""

        self.loaded = True
        self._load(1)

    def set_sort(self, sort: str) -> None:
        if sort == self.sort:
            return
        self.sort = sort
        if self.loaded:
            self.reload()

    def _load(self, number: int) -> None:
        if not self.key:
            return
        self._asked += 1
        asked = self._asked
        self.loading = True
        self.error.set_visible(False)
        self.more.set_sensitive(False)
        if number == 1:
            self._status(_("Loading reviews…"))
        key, sort = self.key, self.sort

        def done(result, error) -> None:
            if self._gone or asked != self._asked:
                return
            self.loading = False
            self.more.set_sensitive(True)
            if error is not None:
                if isinstance(error, AccountError) and error.kind == "not-found":
                    self.set_visible(False)   # the site no longer has the app
                    return
                if number == 1:
                    self._status(error_text(error), retry=True)
                    self.list.set_visible(False)
                    self.more.set_visible(False)
                else:
                    self._say(error_text(error))
                return
            self._draw(result, append=number > 1)

        self.hub.read(key, sort, number, done)

    def _status(self, text: str, *, retry: bool = False) -> None:
        self.status.set_visible(bool(text))
        self.status_text.set_label(text)
        self.retry.set_visible(retry)

    def _say(self, text: str) -> None:
        self.error.set_label(text)
        self.error.set_visible(bool(text))

    # Drawing ------------------------------------------------------------------------------------------------------

    def _draw(self, page: ReviewPage, *, append: bool = False) -> None:
        self.page = page
        if self.rating is not None:
            self.rating.show(page.average, page.count)
        if append:
            known = {review.id for review in self.shown}
            new = [review for review in page.reviews if review.id not in known]
            self.shown += new
        else:
            self.shown = list(page.reviews)
            self.list.remove_all()
            new = self.shown
        for review in new:
            self.list.append(self._row(review))
        self.list.set_visible(bool(self.shown))
        self.more.set_visible(page.more)
        self._status("" if self.shown else _("Nobody has reviewed this app yet."))
        self._draw_mine()

    def refresh_installed(self) -> None:
        """The app was installed or removed: Write a review comes or goes."""

        if self.loaded and self.page is not None:
            self._draw_mine()

    def _draw_mine(self) -> None:
        """The button at the right of the sort: Write a review, or Change your review; or why there is none."""

        member = self.hub.account.account
        mine = self.page.mine if self.page is not None and member is not None else None
        if mine is not None:
            self.write_button.set_label(_("Change your review"))
            self.write_button.set_visible(True)
            self.note.set_visible(False)
        elif self.installed():
            self.write_button.set_label(_("Write a review"))
            self.write_button.set_visible(True)
            self.note.set_visible(False)
        else:
            self.write_button.set_visible(False)
            self.note.set_label(_("Install the app first, then you can review it."))
            self.note.set_visible(True)

    def _row(self, review: Review) -> Gtk.ListBoxRow:
        member = self.hub.account.account is not None
        mine = review.mine and member
        row = Gtk.ListBoxRow(activatable=False)
        row.add_css_class("text-row")
        row.review = review
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        top = Gtk.Box(spacing=8)
        top.append(Stars(review.rating, 14))
        who = label(byline(review.author, review.created) + (_(" (you)") if mine else ""), "secondary", "dim-label",
                    lines=1)
        who.set_hexpand(True)
        top.append(who)
        box.append(top)
        if review.title:
            box.append(label(review.title, "heading"))
        text = label(review.text, "paragraph")
        text.set_selectable(True)
        box.append(text)
        for answer in review.replies:
            reply = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2, margin_start=16, margin_top=4)
            reply.append(secondary(byline(answer.author, answer.created) + (_(" (you)") if answer.mine and member
                                                                              else ""), lines=1))
            words = label(answer.text)
            words.set_selectable(True)
            reply.append(words)
            box.append(reply)

        actions = Gtk.Box(spacing=6, margin_top=2)
        if mine:
            if review.helpful_count:
                count = secondary(ngettext("%d person found it helpful.", "%d people found it helpful.",
                                           review.helpful_count) % review.helpful_count, wrap=False)
                count.set_valign(Gtk.Align.CENTER)
                count.set_margin_end(6)
                actions.append(count)
            for text_, action in ((_("Change"), lambda: self._write()), (_("Delete"), lambda: self._delete(review))):
                actions.append(self._flat(text_, action))
        else:
            helpful = Gtk.ToggleButton(label=self._helpful_label(review.helpful_count), active=review.helpful,
                                       tooltip_text=_("Helpful to you? Press again to take it back"))
            helpful.add_css_class("flat")
            helpful.handler = helpful.connect("toggled", lambda button: self._helpful(button, review))
            actions.append(helpful)
            actions.append(self._flat(_("Reply"), lambda: self._reply(review)))
            actions.append(self._flat(_("Report review"), lambda: self._report(review),
                                      _("Tell the CaramOS team this review does not belong here")))
        box.append(actions)
        row.set_child(box)
        return row

    @staticmethod
    def _helpful_label(count: int) -> str:
        return _("Helpful (%d)") % count if count else _("Helpful")

    @staticmethod
    def _flat(text: str, on_clicked: Callable[[], None], tooltip: str = "") -> Gtk.Button:
        button = Gtk.Button(label=text, tooltip_text=tooltip or None)
        button.add_css_class("flat")
        button.connect("clicked", lambda _button: on_clicked())
        return button

    # What the person does -----------------------------------------------------------------------------------------

    def _signed_in(self, then: Callable[[], None]) -> None:
        """then() at once when signed in; else the sign-in dialog, and then() once signed in (the page is read again
        first, so the person's own review and votes show)."""

        if self.hub.account.account is not None:
            then()
            return
        ask_sign_in(self, self.hub.account, then=lambda _member: self._after_sign_in(then))

    def _after_sign_in(self, then: Callable[[], None]) -> None:
        if self.page is None:
            then()
            return

        def ready() -> bool:
            if self._gone:
                return False
            if self.loading:
                return True   # the account's listener (ReviewsHub) reads the page again: wait for it
            then()
            return False

        GLib.timeout_add(100, ready)

    def _write(self) -> None:
        def go() -> None:
            mine = self.page.mine if self.page is not None else None
            if mine is None and not self.installed():
                self._draw_mine()
                return
            ReviewDialog(self, mine).present(self)

        self._signed_in(go)

    def _delete(self, review: Review) -> None:
        dialog = Adw.AlertDialog(heading=_("Delete your review?"),
                                 body=_("The review and its replies go away for good."))
        dialog.add_response("cancel", _("Cancel"))
        dialog.add_response("delete", _("Delete"))
        dialog.set_response_appearance("delete", Adw.ResponseAppearance.DESTRUCTIVE)
        dialog.set_close_response("cancel")
        dialog.connect("response", lambda _d, response: response == "delete" and self.hub.act(
            lambda member: reviews.delete(member.token, review.id, http=self.hub.http), self._changed))
        dialog.present(self)

    def _helpful(self, button: Gtk.ToggleButton, review: Review) -> None:
        wanted = button.get_active()
        button.handler_block(button.handler)
        button.set_active(review.helpful)   # until the site says so
        button.handler_unblock(button.handler)

        def go() -> None:
            # Signed in just now, the page was read again: the vote may be there already (pressed on the website).
            current = next((r for r in self.shown if r.id == review.id), review)
            if current.helpful == wanted or current.mine:
                return
            button.set_sensitive(False)

            def done(pressed, error) -> None:
                button.set_sensitive(True)
                if error is not None:
                    self._say(error_text(error))
                    return
                count = max(0, current.helpful_count + (1 if pressed else 0) - (1 if current.helpful else 0))
                self._swap(current, replace(current, helpful=pressed, helpful_count=count))

            self.hub.act(lambda member: reviews.helpful(member.token, current.id, http=self.hub.http), done)

        if wanted != review.helpful:
            self._signed_in(go)

    def _swap(self, old: Review, new: Review) -> None:
        self.shown = [new if r.id == old.id else r for r in self.shown]
        row = self.list.get_first_child()
        while row is not None:
            if getattr(row, "review", None) is not None and row.review.id == old.id:
                self.list.insert(self._row(new), row.get_index())
                self.list.remove(row)
                return
            row = row.get_next_sibling()

    def _reply(self, review: Review) -> None:
        self._signed_in(lambda: ReplyDialog(self, review).present(self))

    def _report(self, review: Review) -> None:
        ReportReviewDialog(self, review).present(self)

    def _changed(self, _result=None, error: Exception | None = None) -> None:
        if error is not None:
            self._say(error_text(error))
            return
        self.reload()


# --- Dialogs --------------------------------------------------------------------------------------------------------

class _TextDialog(Adw.Dialog):
    """A dialog with a text to write, Cancel and a main button; it stays open while sending and says what failed."""

    def __init__(self, title: str, prompt: str, hint: str, send_label: str, most: int, text: str = "") -> None:
        super().__init__(title=title, content_width=DIALOG_WIDTH)
        self.most = most
        self.busy = False
        self.send_label = send_label
        self.content = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12, margin_top=12, margin_bottom=24,
                               margin_start=24, margin_end=24)
        self.top = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        self.content.append(self.top)
        self.content.append(label(prompt))
        self.text = Gtk.TextView(wrap_mode=Gtk.WrapMode.WORD_CHAR, accepts_tab=False, top_margin=8, bottom_margin=8,
                                 left_margin=10, right_margin=10)
        self.text.update_property([Gtk.AccessibleProperty.LABEL], [prompt])
        self.text.get_buffer().set_text(text)
        self.text.get_buffer().connect("changed", lambda _buffer: self._update())
        frame = Gtk.ScrolledWindow(child=self.text, min_content_height=TEXT_HEIGHT, max_content_height=TEXT_HEIGHT * 2,
                                   propagate_natural_height=True, hscrollbar_policy=Gtk.PolicyType.NEVER)
        self.content.append(Gtk.Frame(child=frame))
        self.count = hidden(secondary(""))
        self.content.append(self.count)
        if hint:
            self.content.append(secondary(hint))
        self.error = hidden(secondary(""))
        self.error.add_css_class("error")
        self.content.append(self.error)
        buttons = Gtk.Box(spacing=12, halign=Gtk.Align.END)
        cancel = Gtk.Button(label=_("Cancel"))
        cancel.connect("clicked", lambda _button: self.close())
        self.send = Gtk.Button(label=send_label)
        self.send.add_css_class("suggested-action")
        self.send.connect("clicked", lambda _button: self._send())
        buttons.append(cancel)
        buttons.append(self.send)
        self.content.append(buttons)
        view = Adw.ToolbarView(content=self.content)
        view.add_top_bar(Adw.HeaderBar())
        self.set_child(view)
        self.set_focus(self.text)

    def written(self) -> str:
        buffer = self.text.get_buffer()
        return buffer.get_text(buffer.get_start_iter(), buffer.get_end_iter(), False)

    def ready(self) -> bool:
        return not reviews.text_problem(self.written(), self.most)

    def _update(self) -> None:
        length = len(reviews.clean_text(self.written(), self.most + 10000))
        over = length - self.most
        if over > 0:
            self.count.set_label(ngettext("%d character too long.", "%d characters too long.", over) % over)
        else:
            self.count.set_label(ngettext("%d character left.", "%d characters left.", -over) % -over)
        self.count.set_visible(length > self.most * 0.9)
        self.send.set_label(_("Sending…") if self.busy else self.send_label)
        self.send.set_sensitive(self.ready() and not self.busy)

    def _send(self) -> None:
        raise NotImplementedError

    def sending(self, work: Callable[[Account], object], section: ReviewsSection) -> None:
        if self.busy or not self.ready():
            return
        self.busy = True
        self.error.set_visible(False)
        self._update()

        def done(_result, error) -> None:
            self.busy = False
            self._update()
            if error is not None:
                self.error.set_label(error_text(error))
                self.error.set_visible(True)
                if isinstance(error, AccountError) and error.kind == "exists":
                    section.reload()
                return
            self.close()
            section.reload()

        section.hub.act(work, done)


class ReviewDialog(_TextDialog):
    """Write a review, or change the person's own (mine)."""

    def __init__(self, section: ReviewsSection, mine: Review | None) -> None:
        super().__init__(_("Change your review") if mine else _("Write a review"),
                         _("What is good about the app, and what is not?"),
                         _("Everyone can read it, with the name of your VNLF account."),
                         _("Save") if mine else _("Send"), reviews.REVIEW_MAX, mine.text if mine else "")
        self.section = section
        self.mine = mine
        self.rating = mine.rating if mine else 0
        picker = Gtk.Box(spacing=4)
        self.star_buttons: list[Gtk.Button] = []
        for value in reviews.RATINGS:
            button = Gtk.Button(tooltip_text=ngettext("%d star", "%d stars", value) % value)
            button.add_css_class("flat")
            button.connect("clicked", lambda _button, v=value: self.choose(v))
            self.star_buttons.append(button)
            picker.append(button)
        self.star_label = secondary("", wrap=False)
        self.star_label.set_margin_start(8)
        picker.append(self.star_label)
        self.top.append(label(_("How many stars?")))
        self.top.append(picker)
        self._draw_stars()
        self._update()

    def choose(self, value: int) -> None:
        self.rating = value
        self._draw_stars()
        self._update()

    def _draw_stars(self) -> None:
        for value, button in enumerate(self.star_buttons, start=1):
            star = button.get_child()
            if not isinstance(star, Star):
                star = Star(size=24)
                button.set_child(star)
            star.set_fill(1.0 if value <= self.rating else 0.0)
        self.star_label.set_label(star_words(self.rating) if self.rating else _("Pick from 1 to 5 stars."))

    def ready(self) -> bool:
        return self.rating in reviews.RATINGS and super().ready()

    def _send(self) -> None:
        rating, text, mine, http = self.rating, self.written(), self.mine, self.section.hub.http
        page = self.section.page
        if mine is not None:
            work = lambda member: reviews.edit(member.token, mine.id, rating, text, http=http)   # noqa: E731
        else:
            app_id = page.app_id if page is not None else self.section.key
            work = lambda member: reviews.write(member.token, app_id, rating, text, http=http)   # noqa: E731
        self.sending(work, self.section)


class ReplyDialog(_TextDialog):
    def __init__(self, section: ReviewsSection, review: Review) -> None:
        super().__init__(_("Reply"), _("Your reply to %s") % (review.author or _("A member")),
                         _("Everyone can read it, with the name of your VNLF account."), _("Send"), reviews.REPLY_MAX)
        self.section = section
        self.review = review
        quote = label(review.text, "dim-label", lines=3)
        self.top.append(quote)
        self._update()

    def _send(self) -> None:
        text, review, http = self.written(), self.review, self.section.hub.http
        self.sending(lambda member: reviews.reply(member.token, review.id, text, http=http), self.section)


class ReportReviewDialog(Adw.AlertDialog):
    """Report a review to the CaramOS team: why, and a note. It goes as a report about the app (Report this app), so
    the answer shows in Ask for an app."""

    def __init__(self, section: ReviewsSection, review: Review) -> None:
        super().__init__(heading=_("Report this review"),
                         body=_("The CaramOS team reads it and takes the review off if it does not belong. The answer "
                                "shows in Ask for an app."))
        self.section = section
        self.review = review
        self.reason = ""
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        reasons = boxed_list()
        group = None
        for key, text in reason_words().items():
            check = Gtk.CheckButton(group=group, valign=Gtk.Align.CENTER)
            group = group or check
            check.connect("toggled", lambda button, k=key: button.get_active() and self.choose(k))
            row = Adw.ActionRow(title=GLib.markup_escape_text(text), activatable_widget=check)
            row.add_prefix(check)
            reasons.append(row)
        box.append(reasons)
        self.note = Adw.EntryRow(title=_("Note (optional)"))
        notes = boxed_list()
        notes.append(self.note)
        box.append(notes)
        self.set_extra_child(box)
        self.add_response("cancel", _("Cancel"))
        self.add_response("send", _("Send"))
        self.set_response_appearance("send", Adw.ResponseAppearance.SUGGESTED)
        self.set_response_enabled("send", False)
        self.set_close_response("cancel")
        self.connect("response", self._answered)

    def choose(self, reason: str) -> None:
        self.reason = reason
        self.set_response_enabled("send", True)

    def _answered(self, _dialog, response: str) -> None:
        if response != "send" or not self.reason:
            return
        note = reviews.report_note(self.review, self.reason, self.note.get_text()[:500], words=reason_words())
        self.section.hub.report(self.section.subject, note)


# --- What the pages share -------------------------------------------------------------------------------------------

class ReviewsHub:
    """The window's part in the reviews: the account, the apps API's pool and list of apps (for a catalog app's page
    on the site), the reporter (Report this app), and the sections of the open pages, read again when the person signs
    in or out."""

    def __init__(self, *, account: AccountState, catalog=None, api=None, reporter=None, http=None) -> None:
        self.account = account
        self.catalog = catalog
        self.api = api
        self.pool = getattr(api, "pool", None)
        self.reporter = reporter
        self.http = http or account.http
        self.sections: weakref.WeakSet[ReviewsSection] = weakref.WeakSet()
        account.connect(self._account_changed)

    def _account_changed(self, _member) -> None:
        for section in list(self.sections):
            if not section._gone and section.loaded and section.get_root() is not None:
                section.reload()

    def read(self, key: str, sort: str, number: int, done: Callable[[object, Exception | None], None]) -> None:
        """A page of reviews: signed in with the account's token (renewed when it runs out), else without."""

        def anonymous() -> None:
            background(lambda: reviews.page(key, sort=sort, number=number, http=self.http), done, pool=self.pool)

        if self.account.account is None:
            anonymous()
            return

        def signed_in(result, error) -> None:
            if isinstance(error, AccountError) and error.kind == "expired":
                anonymous()   # signed out meanwhile: the page as everyone sees it
            else:
                done(result, error)

        self.account.run(lambda member: reviews.page(key, sort=sort, number=number, token=member.token,
                                                     http=self.http), signed_in)

    def act(self, work: Callable[[Account], object], done: Callable[[object, Exception | None], None]) -> None:
        self.account.run(work, done)

    def report(self, subject, note: str) -> None:
        if self.reporter is None or subject is None:
            return
        draft = self.reporter.make(subject, "other")
        self.reporter.send(draft, note, False)

    # The pages ----------------------------------------------------------------------------------------------------

    def for_site(self, site, *, installed: Callable[[], bool], subject) -> tuple[RatingLine | None,
                                                                                 ReviewsSection | None]:
        """The stars and the section for an app of the site (ui/site_detail.py); (None, None) for an app of the
        Ubuntu archive, which the site does not have."""

        if site.apt_package or not reviews.APP_KEY_RE.fullmatch(site.slug or ""):
            return None, None
        line = RatingLine()
        line.show(site.rating, site.review_count)
        return line, ReviewsSection(self, key=site.slug, installed=installed, subject=subject, rating=line)

    def for_app(self, app, *, installed: Callable[[], bool], subject) -> tuple[RatingLine, ReviewsSection]:
        """The stars and the section for a catalog app: both stay hidden until its page on the site is found."""

        line = RatingLine()

        def find() -> str:
            site_apps = self.api.site_apps() if self.api is not None and hasattr(self.api, "site_apps") else []
            slug = reviews.site_slug(app, self.catalog, site_apps) if self.catalog is not None else ""
            if slug:
                found = next((s for s in site_apps if s.slug == slug), None)
                if found is not None:
                    GLib.idle_add(lambda: (line.show(found.rating, found.review_count), False)[1])
            return slug

        return line, ReviewsSection(self, key=None, installed=installed, subject=subject, rating=line, find=find)


def site_parts(hub: ReviewsHub | None, site, installed: Callable[[], bool]):
    """(stars, section) for the page of a site app; (None, None) without the hub (the tests of other parts)."""

    if hub is None:
        return None, None
    return hub.for_site(site, installed=installed, subject=app_reports.subject_of_site(site))


def catalog_parts(hub: ReviewsHub | None, app, installed: Callable[[], bool]):
    """(stars, section) for the page of a catalog app; (None, None) without the hub."""

    if hub is None:
        return None, None
    return hub.for_app(app, installed=installed, subject=app_reports.subject_of_app(app))


def installed_changed(section: ReviewsSection | None) -> None:
    if section is not None:
        section.refresh_installed()
