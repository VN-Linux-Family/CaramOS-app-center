"""The page of an app of the VNLF apps site: what it is, its screenshots, who makes it, how people rate it, its links.

The site's text is typed by the community, so it is shown as plain text only. An app with a Flathub id installs from
Flathub through the App Center's own flow (on_action("install")); any other app gets the developer's download page,
which the App Center never installs from. Screenshots are fetched one by one in a thread, shrunk, and kept in memory
only; one that is not a picture, or is too big to decode, is skipped.
"""

from __future__ import annotations

import re
import urllib.parse
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from html import unescape

import gi

gi.require_version("GdkPixbuf", "2.0")
from gi.repository import Adw, Gdk, GdkPixbuf, GLib, Gtk  # noqa: E402

from ..i18n import _, ngettext, prefers_vietnamese  # noqa: E402

from ..apps_api import SITE_APP_URL, SiteApp, SiteAppDetail  # noqa: E402
from ..plan import format_size  # noqa: E402
from .common import (JobProgress, background, boxed_list, clamp, generic_icon, label, open_uri, page_box, page_title,  # noqa: E402
                     paragraph, picture_data_fits, scrolled, secondary, section, themed_image)
from .detail import display_url  # noqa: E402
from .icons import IconLoader  # noqa: E402

MB = 1000 * 1000
SHOT_WIDTH, SHOT_HEIGHT = 720, 420
MAX_SHOTS = 8
ICON_SIZE = 64   # the large icon of the page
MAX_DESCRIPTION = 3000


def plain_text(html: str) -> str:
    """The site's description (a little HTML) as plain text: paragraphs, list items and line breaks kept."""

    text = re.sub(r"(?i)</p\s*>|</ul\s*>|</ol\s*>|</h\d\s*>", "\n\n", html)
    text = re.sub(r"(?i)<br\s*/?>", "\n", text)
    text = re.sub(r"(?i)<li[^>]*>", "\n• ", text)
    text = unescape(re.sub(r"<[^>]*>", "", text))
    lines = [" ".join(line.split()) for line in text.splitlines()]
    text = re.sub(r"\n{3,}", "\n\n", "\n".join(lines)).strip()
    return text if len(text) <= MAX_DESCRIPTION else text[:MAX_DESCRIPTION].rstrip() + "…"


def made_by_sentence(developer: str, licence: str) -> str:
    """"By KDE, licensed GPL-3.0."; the part the site does not know is left out."""

    licence = licence.removeprefix("LicenseRef-")
    if developer and licence:
        return _("By %(developer)s, licensed %(license)s.") % {"developer": developer, "license": licence}
    if developer:
        return _("By %s.") % developer
    if licence:
        return _("Licensed %s.") % licence
    return ""


def rating_sentence(rating: float | None, count: int) -> str:
    if rating is None or count <= 0:
        return ""
    value = f"{rating:.1f}"
    if prefers_vietnamese():
        value = value.replace(".", ",")
    return ngettext("Rated %(rating)s out of 5 from %(count)d review.",
                    "Rated %(rating)s out of 5 from %(count)d reviews.", count) % {"rating": value, "count": count}


def shrink(data: bytes) -> GdkPixbuf.Pixbuf | None:
    """The picture in data, no larger than a screenshot slot; None when it is not a picture, or one too big to decode
    (common.picture_data_fits reads its size first)."""

    if not picture_data_fits(data):
        return None
    loader = GdkPixbuf.PixbufLoader()

    def prepared(_loader, width: int, height: int) -> None:
        if width > SHOT_WIDTH or height > SHOT_HEIGHT:
            scale = min(SHOT_WIDTH / width, SHOT_HEIGHT / height)
            loader.set_size(max(1, int(width * scale)), max(1, int(height * scale)))

    loader.connect("size-prepared", prepared)
    try:
        loader.write(data)
        loader.close()
    except GLib.Error:
        try:
            loader.close()
        except GLib.Error:
            pass
        return None
    return loader.get_pixbuf()


class SiteDetailPage(Adw.NavigationPage):
    def __init__(self, detail: SiteAppDetail, *, installed: bool, on_action: Callable[[str], None],
                 elsewhere: bool = False, fetch_size: Callable[[str], object] | None = None,
                 fetch_shot: Callable[[str], bytes | None] | None = None,
                 fetch_icon: Callable[[str], object] | None = None, icons: IconLoader | None = None,
                 icon_scale: int = 1, job: tuple[str, int] | None = None, pool: ThreadPoolExecutor | None = None,
                 rating: Gtk.Widget | None = None, reviews: Gtk.Widget | None = None) -> None:
        """on_action gets "install", "open", "remove" or "report" (Report this app). The fetch_* functions block (they
        run in threads): the size from Flathub, a screenshot's bytes, an icon's file; without them the page asks for
        nothing. The icon comes from icons, the window's loader (at icon_scale), or from a loader of its own made over
        fetch_icon. job: (action, percent) while the app is being installed or removed: its progress takes the buttons'
        place (set_job). pool: the apps API's pool, where the fetches run; without one each fetch gets a thread.
        elsewhere: installed another way than from Flathub (SearchView.installed_elsewhere, Flameshot's package): the
        page says so instead of the size of the Flathub copy, which this computer does not have. rating and reviews (ui/reviews.py): the stars near
        the top in place of the rating sentence, and the Reviews section above Report this app."""

        app = detail.app
        super().__init__(title=app.name, tag="detail")
        self.app = app
        self._on_action = on_action
        self._installed = installed
        self._elsewhere = elsewhere
        self._fetch_size = fetch_size
        self._job = job
        self._gone = False
        self._pool = pool
        self._rating = rating
        self.connect("hidden", self._on_hidden)
        self.connect("unrealize", self._on_hidden)   # taken out of the window (replaced or closed): stop fetching

        box = page_box()
        self.size_label = secondary("")
        self.size_label.set_visible(False)
        box.append(self._header(app))
        box.append(self._screenshots())
        description = plain_text(app.description)
        if description:
            box.append(section(_("About"), self._text_row(description)))
        if app.website_url or app.source_code_url or not app.apt_package:
            box.append(section(_("Links"), self._links(app)))
        if reviews is not None:
            box.append(reviews)
        from .report import report_button

        box.append(report_button(lambda: self._on_action("report")))   # Report this app (ui/report.py)

        view = Adw.ToolbarView()
        view.add_top_bar(Adw.HeaderBar())
        self.scroller = scrolled(clamp(box))
        view.set_content(self.scroller)
        self.set_child(view)

        if icons is None and fetch_icon is not None:
            icons = IconLoader(fetch_icon, workers=1)
        if icons is not None and app.icon_url:
            icons.load(app.icon_url, ICON_SIZE, icon_scale, self._icon_arrived)
        self._ask_size()
        if fetch_shot is not None and detail.screenshots:
            self._fetch_shots(detail.screenshots[:MAX_SHOTS], fetch_shot)

    # Page parts ------------------------------------------------------------------------------

    def _header(self, app: SiteApp) -> Gtk.Widget:
        header = Gtk.Box(spacing=16)
        self.icon = generic_icon(ICON_SIZE)
        self.icon.set_valign(Gtk.Align.START)
        header.append(self.icon)
        texts = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4, valign=Gtk.Align.CENTER, hexpand=True)
        texts.append(page_title(app.name))
        if app.short_desc:
            texts.append(paragraph(label(app.short_desc, "paragraph")))
        texts.append(self.size_label)
        rating = "" if self._rating is not None else rating_sentence(app.rating, app.review_count)
        for sentence in (made_by_sentence(app.developer, app.license), rating):
            if sentence:
                texts.append(secondary(sentence))
        if self._rating is not None:
            texts.append(self._rating)
        self.origin_label = secondary("")
        texts.append(self.origin_label)
        self._say_origin()
        header.append(texts)
        self.buttons = Gtk.Box(spacing=12, valign=Gtk.Align.START)
        self._fill_buttons()
        header.append(self.buttons)
        return header

    def _say_origin(self) -> None:
        """Where the app comes from, or that it is here already another way: read again when that changed."""

        app, text = self.app, ""
        if self._elsewhere:
            text = _("Already installed, not from Flathub.")
        elif app.apt_package:
            text = _("From the Ubuntu software archive.")
        elif not app.flatpak_id:
            text = _("The App Center cannot install this app yet. The developer's page explains how to install it.")
        self.origin_label.set_label(text)
        self.origin_label.set_visible(bool(text))

    def _ask_size(self) -> None:
        """The size of the Flathub copy, unless the app is here another way."""

        fetch_size, app_id = self._fetch_size, self.app.flatpak_id
        if fetch_size is not None and app_id and not self._elsewhere:
            self._fetch(lambda: fetch_size(app_id), self._size_arrived)

    def _fill_buttons(self) -> None:
        app, buttons = self.app, self.buttons
        current = buttons.get_first_child()
        installable = bool(app.flatpak_id or app.apt_package)
        if self._job is not None and installable:
            if isinstance(current, JobProgress):
                current.set_job(*self._job)
                return
            while current is not None:
                buttons.remove(current)
                current = buttons.get_first_child()
            progress = JobProgress()
            progress.set_job(*self._job)
            buttons.append(progress)
            return
        while current is not None:
            buttons.remove(current)
            current = buttons.get_first_child()
        if installable and self._installed:
            if app.flatpak_id or app.desktop_id:
                buttons.append(self._button(_("Open"), lambda: self._on_action("open"), "suggested-action"))
            buttons.append(self._button(_("Remove"), lambda: self._on_action("remove")))
        elif installable:
            buttons.append(self._button(_("Install"), lambda: self._on_action("install"), "suggested-action"))
        elif app.download_url or app.website_url:
            url = app.download_url or app.website_url
            buttons.append(self._button(_("Open the download page"), lambda: open_uri(self, url), "suggested-action"))

    def set_job(self, job: tuple[str, int] | None, *, installed: bool | None = None,
                elsewhere: bool | None = None) -> None:
        """The app is being installed or removed (job = (action, percent)) or no longer is (None): the buttons or the
        progress. installed: what is installed now, for the buttons that come back. elsewhere: whether it is here
        another way than from Flathub now (Flameshot's package was removed: the page no longer says it is here)."""

        if elsewhere is not None and elsewhere != self._elsewhere:
            self._elsewhere = elsewhere
            self._say_origin()
            self.size_label.set_visible(False)
            self._ask_size()
        installed = self._installed if installed is None else installed
        if (job, installed) == (self._job, self._installed):
            return   # drawn again only when something changed (a button keeps the keyboard focus)
        self._job, self._installed = job, installed
        self._fill_buttons()

    @staticmethod
    def _button(text: str, on_clicked: Callable[[], None], *css: str) -> Gtk.Button:
        button = Gtk.Button(label=text, valign=Gtk.Align.CENTER)
        button.add_css_class(css[0] if css else "tinted")   # DESIGN.md: the main button forest green, the rest tinted
        button.connect("clicked", lambda _button: on_clicked())
        return button

    def _screenshots(self) -> Gtk.Widget:
        """A carousel that shows itself when its first screenshot arrives."""

        self.carousel = Adw.Carousel(allow_scroll_wheel=True, allow_long_swipes=True)
        dots = Adw.CarouselIndicatorDots(carousel=self.carousel, visible=False)
        self.dots = dots
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8, visible=False)
        box.append(self.carousel)
        box.append(dots)
        return box

    @staticmethod
    def _text_row(text: str) -> Gtk.ListBox:
        listbox = boxed_list()
        row = Gtk.ListBoxRow(activatable=False)
        row.add_css_class("text-row")
        row.set_child(label(text))
        listbox.append(row)
        return listbox

    def _links(self, app: SiteApp) -> Gtk.ListBox:
        listbox = boxed_list()
        entries = [(_("Website"), app.website_url), (_("Source code"), app.source_code_url)]
        if not app.apt_package:   # the archive's apps are not on the site
            entries.append((_("See it on the VNLF apps site"),
                            SITE_APP_URL.format(slug=urllib.parse.quote(app.slug, safe=""))))
        for title, url in entries:
            if not url:
                continue
            row = Gtk.ListBoxRow(activatable=True)
            row.url = url
            row.add_css_class("text-row")
            box = Gtk.Box(spacing=12)
            column = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2, hexpand=True)
            column.append(label(title, "row-title"))
            column.append(secondary(display_url(url), lines=1))
            box.append(column)
            arrow = themed_image("adw-external-link-symbolic", "external-link-symbolic")
            arrow.set_valign(Gtk.Align.CENTER)
            box.append(arrow)
            row.set_child(box)
            row.set_tooltip_text(_("Open %s in the web browser") % display_url(url))
            listbox.append(row)
        listbox.connect("row-activated", lambda widget, row: open_uri(widget, row.url))
        return listbox

    # What arrives later ----------------------------------------------------------------------

    def _on_hidden(self, _page) -> None:
        self._gone = True

    def _alive(self) -> bool:
        return not self._gone and self.get_root() is not None

    def _fetch(self, work: Callable[[], object], arrived: Callable[[object], None]) -> None:
        def done(result, error) -> None:
            if self._alive():
                arrived(None if error is not None else result)   # a failed extra (size) only leaves the page without it

        background(work, done, pool=self._pool)

    def _icon_arrived(self, texture) -> None:
        # Not _alive(): an icon the loader keeps comes inside load(), before the page is in a window.
        if not self._gone:
            self.icon.set_from_paintable(texture)

    def _size_arrived(self, info) -> None:
        size = getattr(info, "installed_size", 0)
        if size:
            self.size_label.set_label(_("From Flathub, about %s.") % format_size(max(1, round(size / MB))))
            self.size_label.set_visible(True)

    def _fetch_shots(self, urls: tuple[str, ...], fetch_shot: Callable[[str], bytes | None]) -> None:
        """One job, one screenshot after the other, so they stay in the site's order."""

        def run() -> None:
            for url in urls:
                if self._gone:
                    return
                try:
                    data = fetch_shot(url)
                    pixbuf = shrink(data) if data else None
                except Exception:
                    pixbuf = None
                if pixbuf is None:
                    continue

                def deliver(pixbuf=pixbuf) -> bool:
                    if self._alive():
                        self._add_shot(pixbuf)
                    return False

                GLib.idle_add(deliver)

        background(run, lambda _result, _error: None, pool=self._pool)

    def _add_shot(self, pixbuf: GdkPixbuf.Pixbuf) -> None:
        picture = Gtk.Picture.new_for_paintable(Gdk.Texture.new_for_pixbuf(pixbuf))
        picture.set_content_fit(Gtk.ContentFit.CONTAIN)
        picture.set_size_request(-1, min(pixbuf.get_height(), SHOT_HEIGHT))
        self.carousel.append(picture)
        self.carousel.get_parent().set_visible(True)
        self.dots.set_visible(self.carousel.get_n_pages() > 1)
