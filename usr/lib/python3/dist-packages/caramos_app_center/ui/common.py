"""Small widget helpers shared by the App Center pages.

The look follows CaramOS's design rules (DESIGN.md in the CaramOS repository): libadwaita's own header bars,
surfaces and boxed lists, the forest green accent as the only colour, two font weights, and words instead of
chips: where an app comes from and how big it is reads as a sentence.
"""

from __future__ import annotations

import os
import threading
from collections import OrderedDict
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from html import escape
from pathlib import Path

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
gi.require_version("GdkPixbuf", "2.0")
from gi.repository import Adw, Gdk, GdkPixbuf, Gio, GLib, Gtk, Pango  # noqa: E402

from ..i18n import _  # noqa: E402

from .. import availability  # noqa: E402
from ..catalog import App, data_dir, more_apps_url  # noqa: E402
from ..plan import format_size  # noqa: E402

SYSTEM_LOGO = Path("/usr/share/pixmaps/caramos-logo.png")
MORE_APPS_SITE = "apps.vietnamlinuxfamily.net"
# Content width of the list pages, reached only when the window has room for it. Adw.Clamp eases the column from
# TIGHTENING_WIDTH up to it as the page widens: maximized, a 1366 px screen shows a column of about 970 px and a Full
# HD screen 1040 px. A page narrower than TIGHTENING_WIDTH uses its whole width.
CONTENT_WIDTH = 1040
TIGHTENING_WIDTH = 720
# Find apps lays its apps out as tiles in up to 3 columns, so its page is wider than the list pages.
FIND_APPS_WIDTH = 1240
# The widest or tallest picture of the apps site the App Center decodes, in pixels: a bigger one takes a lot of memory
# to decode (a PNG of 20,000 by 20,000 pixels is 1.6 GB), so its header is read first (picture_fits).
MAX_PICTURE_SIDE = 4096


def open_uri(parent: Gtk.Widget, uri: str) -> None:
    root = parent.get_root()
    Gtk.UriLauncher.new(uri).launch(root if isinstance(root, Gtk.Window) else None, None, None, None)


def open_more_apps(parent: Gtk.Widget, query: str = "", category: str = "") -> None:
    """Open the VNLF app site in the default browser, searching for query or showing a category."""

    open_uri(parent, more_apps_url(query, category))


def logo_path() -> Path:
    """The CaramOS logo; next to the data directory when running from the source tree."""

    if SYSTEM_LOGO.is_file():
        return SYSTEM_LOGO
    return data_dir().parent / "pixmaps" / "caramos-logo.png"


def load_css() -> None:
    display = Gdk.Display.get_default()
    base = Gtk.CssProvider()
    base.load_from_path(str(data_dir() / "style.css"))
    Gtk.StyleContext.add_provider_for_display(display, base, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION)
    dark = Gtk.CssProvider()
    dark.load_from_path(str(data_dir() / "style-dark.css"))
    manager = Adw.StyleManager.get_default()

    def apply(*_args) -> None:
        if manager.get_dark():
            Gtk.StyleContext.add_provider_for_display(display, dark, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION + 1)
        else:
            Gtk.StyleContext.remove_provider_for_display(display, dark)

    manager.connect("notify::dark", apply)
    apply()


def label(text: str, *classes: str, wrap: bool = True, xalign: float = 0.0, lines: int = 0,
          heading: bool = False) -> Gtk.Label:
    """A left-aligned label; lines=1 keeps it on one line and ends it with "…" when it does not fit. heading: what
    screen readers announce as a heading."""

    if heading:
        widget = Gtk.Label(label=text, xalign=xalign, accessible_role=Gtk.AccessibleRole.HEADING)
    else:
        widget = Gtk.Label(label=text, xalign=xalign)
    if lines:
        widget.set_lines(lines)
        widget.set_ellipsize(Pango.EllipsizeMode.END)
        widget.set_wrap(lines > 1)
        if lines == 1:
            widget.set_single_line_mode(True)
    else:
        widget.set_wrap(wrap)
    widget.set_wrap_mode(Pango.WrapMode.WORD_CHAR)
    for css_class in classes:
        widget.add_css_class(css_class)
    return widget


def secondary(text: str, *classes: str, wrap: bool = True, xalign: float = 0.0, lines: int = 0) -> Gtk.Label:
    """Secondary text: smaller and in the secondary text colour."""

    return label(text, "dim-label", "secondary", *classes, wrap=wrap, xalign=xalign, lines=lines)


class JobProgress(Gtk.Box):
    """What an install or removal shows where its button was: the words with the percent above a progress bar.
    compact: for a row of a list; the pages of apps have the wider bar."""

    def __init__(self, *, compact: bool = False) -> None:
        super().__init__(orientation=Gtk.Orientation.VERTICAL, spacing=4, valign=Gtk.Align.CENTER)
        self.text = secondary("", wrap=False, xalign=1.0 if compact else 0.0)
        self.bar = Gtk.ProgressBar(width_request=120 if compact else 240, valign=Gtk.Align.CENTER)
        self.append(self.text)
        self.append(self.bar)

    def set_job(self, action: str, percent: int) -> None:
        """action: "remove" says Removing; anything else Installing."""

        percent = max(0, min(100, int(percent)))
        if action == "remove":
            text = _("Removing… %d%%") % percent if percent else _("Removing…")
        else:
            text = _("Installing… %d%%") % percent if percent else _("Installing…")
        self.text.set_label(text)
        self.bar.set_fraction(percent / 100)
        self.update_property([Gtk.AccessibleProperty.LABEL], [text])


def link_label(text: str, link_text: str, uri: str, *classes: str, tooltip: str = "",
               on_open: Callable[[], None] | None = None) -> Gtk.Label:
    """A sentence followed by a link; the link opens in the web browser, or calls on_open instead."""

    markup = escape(text)
    if text:
        markup += " "
    title = f' title="{escape(tooltip)}"' if tooltip else ""
    markup += f'<a href="{escape(uri)}"{title}>{escape(link_text)}</a>'
    widget = label("", *classes)
    widget.set_markup(markup)

    def activate(widget_: Gtk.Label, target: str) -> bool:
        if on_open is not None:
            on_open()
        else:
            open_uri(widget_, target)
        return True

    widget.connect("activate-link", activate)
    return widget


def quiet_while_open(button: Gtk.MenuButton) -> Gtk.MenuButton:
    """The button without its tooltip while its menu is open: the menu is the button's child, so the button's tooltip
    showed over the menu's items (owner check 13/12: "Menu" over About, as the account button's over Sign out)."""

    text = button.get_tooltip_text()
    button.connect("notify::active", lambda button, _pspec: button.set_tooltip_text(
        None if button.get_active() else text))
    return button


def theme_icon(*names: str) -> Gio.Icon:
    """The first of the names the icon theme has. GTK looks for every name in a theme before it looks in the themes
    that theme inherits, so with all the names at once a fallback the theme draws beats an app's own icon that only
    hicolor has: CopyQ, Sticky Notes and App Center itself showed Tela-circle's plain icon."""

    names = [name for name in names if name]
    display = Gdk.Display.get_default()
    if display is not None:
        theme = Gtk.IconTheme.get_for_display(display)
        for name in names:
            if theme.has_icon(name):
                return Gio.ThemedIcon.new(name)
    return Gio.ThemedIcon.new_from_names(names or ["application-x-executable"])


# The most icons IconPins holds: about what the longest pages show at once (System parts, Installed), so the pages
# never wait on it, and at most a few MB of icon pictures (an icon of 32 px is 4 KB).
MAX_PINNED_ICONS = 400


class IconPins:
    """The icon theme's own pictures of the themed icons the App Center's images show, held while the theme lasts.

    GTK 4.14 (and 4.16, 4.18, still on main) can crash in gtk_icon_theme_lookup_icon. Its icon cache keeps the
    pictures it hands out without a reference of its own; a picture that nobody holds any more is dropped, and a
    picture whose last holder was an icon-loading thread of GTK's is dropped in that thread. If the main thread finds
    that same picture in the cache at that moment, it takes a picture that is already gone (GLib says "object_ref:
    assertion '!object_already_finalized' failed") and the App Center dies with SIGSEGV. Seen in the VM test of 1.4.0
    on System parts, where a page draws its rows again (the "caramos-logo" of the CaramOS parts, 32 px). A picture
    held here is never dropped by one of GTK's threads, so the main thread never finds a dropped one of ours. The
    pictures go when the icon theme changes (GTK empties its cache then) and the oldest go after MAX_PINNED_ICONS."""

    def __init__(self, limit: int = MAX_PINNED_ICONS) -> None:
        self.limit = limit
        self._pins: OrderedDict[tuple, Gdk.Paintable] = OrderedDict()
        self._themes: set[int] = set()

    def __len__(self) -> int:
        return len(self._pins)

    def pin(self, image: Gtk.Image, icon: Gio.Icon) -> Gdk.Paintable | None:
        """Hold the picture GTK draws for icon in image, at the image's pixel size; None when the image has no pixel
        size or the icon is not a theme's (GTK then looks it up with other keys)."""

        size = image.get_pixel_size()
        if size <= 0 or not isinstance(icon, Gio.ThemedIcon):
            return None
        theme = Gtk.IconTheme.get_for_display(image.get_display())
        if hash(theme) not in self._themes:
            self._themes.add(hash(theme))
            theme.connect("changed", lambda _theme: self._pins.clear())
        scale, direction = image.get_scale_factor(), image.get_direction()
        # GtkImage asks with these exact arguments (gtkiconhelper.c, ensure_paintable_for_gicon, with -gtk-icon-style
        # left at "requested"): the same key in the cache, so the same picture.
        key = (hash(theme), tuple(icon.get_names()), size, scale, int(direction))
        paintable = self._pins.get(key)
        if paintable is not None:
            self._pins.move_to_end(key)
            return paintable
        paintable = theme.lookup_by_gicon(icon, size, scale, direction, Gtk.IconLookupFlags.PRELOAD)
        self._pins[key] = paintable
        while len(self._pins) > self.limit:
            self._pins.popitem(last=False)
        return paintable


ICON_PINS = IconPins()


def set_theme_icon(image: Gtk.Image, *names: str) -> None:
    """Show the first of the names the icon theme has (theme_icon) in image, at the pixel size the image already has,
    with its picture held (IconPins)."""

    icon = theme_icon(*names)
    image.set_from_gicon(icon)
    ICON_PINS.pin(image, icon)


def themed_image(*names: str, size: int = 16) -> Gtk.Image:
    """An icon from the icon theme, trying names in order (icon themes do not all have the newer names)."""

    image = Gtk.Image()
    image.set_pixel_size(size)
    set_theme_icon(image, *names)
    return image


def app_icon(app: App, size: int) -> Gtk.Image:
    """The icon of a catalog app. Its file is read only while the image is on screen, at the size it is drawn, and let
    go when it leaves (owner 13/12): a folded group of the picker or a section not open holds no picture. Kept as files
    are, at 128 px, the catalog's icons took 24 MB."""

    path = app.icon_path(data_dir() / "icons")
    if path and path.is_file():
        image = Gtk.Image()
        image.connect("map", _show_icon_file, path, size)
        image.connect("unmap", lambda shown: shown.clear())
    else:
        # An icon of the theme; one that another theme lacks ("tangram" is Tela-circle's) falls back to a plain one.
        image = Gtk.Image(pixel_size=size)
        set_theme_icon(image, app.icon_name, "application-x-executable")
    image.set_pixel_size(size)
    image.set_valign(Gtk.Align.CENTER)
    image.add_css_class("app-icon")
    return image


def _show_icon_file(image: Gtk.Image, path: Path, size: int) -> None:
    pixels = size * image.get_scale_factor()
    try:
        pixbuf = GdkPixbuf.Pixbuf.new_from_file_at_scale(str(path), pixels, pixels, True)
    except GLib.Error:
        set_theme_icon(image, "application-x-executable")
        return
    image.set_from_paintable(Gdk.Texture.new_for_pixbuf(pixbuf))


def generic_icon(size: int) -> Gtk.Image:
    """The icon of an app whose own icon is missing, still loading or not a picture."""

    image = themed_image("application-x-executable", size=size)
    image.set_valign(Gtk.Align.CENTER)
    image.add_css_class("app-icon")
    return image


def picture_fits(path: str) -> bool:
    """Whether the file is a picture gdk-pixbuf knows, at most MAX_PICTURE_SIDE wide and tall: its header says, before
    anything decodes it."""

    found, width, height = GdkPixbuf.Pixbuf.get_file_info(path)
    return found is not None and 0 < width <= MAX_PICTURE_SIDE and 0 < height <= MAX_PICTURE_SIDE


def picture_data_fits(data: bytes) -> bool:
    """picture_fits for a picture in memory (a screenshot): gdk-pixbuf reads the header from a file kept in memory only
    (memfd), so nothing is written to the disk."""

    try:
        descriptor = os.memfd_create("caramos-app-center-picture", os.MFD_CLOEXEC)
    except OSError:
        return False
    try:
        with os.fdopen(descriptor, "wb", closefd=False) as handle:
            handle.write(data)
        return picture_fits(f"/proc/self/fd/{descriptor}")
    finally:
        os.close(descriptor)


def set_icon_file(image: Gtk.Image, path: Path | None) -> bool:
    """Show the picture in path in image; a file that is not a picture, or one too big to decode (picture_fits), leaves
    the icon as it is."""

    if path is None or not picture_fits(str(path)):
        return False
    try:
        texture = Gdk.Texture.new_from_filename(str(path))
    except GLib.Error:
        return False
    image.set_from_paintable(texture)
    return True


def background(work: Callable[[], object], done: Callable[[object, Exception | None], None], *,
               pool: ThreadPoolExecutor | None = None) -> None:
    """Run work in a thread (on pool, when given), then done(result, error) in the main loop (error is the exception
    work raised). A pool that was shut down (the window was destroyed) drops the work."""

    def run() -> None:
        try:
            result, error = work(), None
        except Exception as exc:   # whatever the work raised goes to done
            result, error = None, exc

        def deliver() -> bool:
            done(result, error)
            return False

        GLib.idle_add(deliver)

    if pool is None:
        threading.Thread(target=run, daemon=True).start()
        return
    try:
        pool.submit(run)
    except RuntimeError:
        pass


class Preedit:
    """The word an input method still holds in a search box. Lotus, as CaramOS sets it up (Mode="Preedit"), keeps the
    word being typed as the preedit: the box's text widget draws it at the cursor, but the box's text has it only once
    Lotus commits it (a space, Enter, a click elsewhere), so the box's changed and search-changed signals miss it. GTK 4
    has no getter for it: the text widget's preedit-changed gives the word at each change, "" once the input method
    commits or drops it, and the text widget draws the last one it gave, so the word recorded here is the one the box
    shows."""

    def __init__(self, entry: Gtk.SearchEntry, on_change: Callable[[], None], *, wait: int = 0) -> None:
        """on_change(): the word changed (the box's own signals tell a change of its text), at once, or wait ms after
        the word's last change if the box is still in a window then."""

        self.entry = entry
        self.word = ""
        self._on_change = on_change
        self._wait = wait
        self._timer = 0
        entry.get_delegate().connect("preedit-changed", self._changed)

    def _changed(self, _text: Gtk.Text, word: str) -> None:
        if word == self.word:
            return
        self.word = word
        if not self._wait:
            self._on_change()
            return
        if self._timer:
            GLib.source_remove(self._timer)
        self._timer = GLib.timeout_add(self._wait, self._waited)

    def _waited(self) -> bool:
        self._timer = 0
        if self.entry.get_root() is not None:
            self._on_change()
        return False

    def shown_text(self) -> str:
        """What the box shows: its text with the word at the cursor, where the text widget draws it."""

        text = self.entry.get_text()
        if not self.word:
            return text
        cursor = self.entry.get_position()
        return text[:cursor] + self.word + text[cursor:]


def logo(size: int) -> Gtk.Widget:
    path = logo_path()
    if path.is_file():
        image = Gtk.Image.new_from_file(str(path))
    else:
        image = Gtk.Image.new_from_icon_name("system-software-install")
    image.set_pixel_size(size)
    return image


def source_label(source: str) -> str:
    """The source label of an app (owner, 2026-12-11): where it is installed from, in a few words. The App
    Center's own apps say it on their tile and page, so an app from a developer's .deb is never taken for a Flathub
    app; a community build says that it is not the developer's."""

    return {
        "flathub": _("Flathub"),
        "ubuntu": _("Ubuntu software archive"),
        "caramos": _("Comes with CaramOS"),
        "caramos-package": _("CaramOS software archive"),
        "vendor-apt": _("The developer's apt repository"),
        "vendor-deb": _("The developer's .deb"),
        "vendor-appimage": _("The developer's AppImage"),
        "vendor-archive": _("The developer's archive"),
        "cli": _("Command-line tool (CLI)"),
        "vendor-flatpak": _("The developer's Flatpak"),
        "wine": _("The Windows version through Wine"),
        "community": _("Community build, not the developer's"),
        "website": _("Website"),
    }[source]


def source_caption(source: str) -> str:
    """The label as a tile's line: "Source: Flathub"."""

    return _("Source: %s") % source_label(source)


def with_entry_source(entry, sentence: str) -> str:
    """The line of an Installed or Updates row of a catalog app with several sources, with where its copy comes from
    first, as its page's rows name it (owner 14/12): "Source: Flathub. Plays videos." Any other entry: the line."""

    names = getattr(entry, "catalog_sources", ())
    if not names:
        return sentence
    caption = _("Source: %s") % ", ".join(source_label(name) for name in names) + "."
    return f"{caption} {sentence}".strip()


def source_sentence(app: App) -> str:
    """Where the app comes from and how much it takes, as one sentence: "Source: Flathub, about 1.3 GB." """

    if app.source == "website":
        # Nothing to download: a launcher for the site.
        if not app.web_window:
            return _("A website that opens in your web browser.")
        if app.block_ads:
            return _("A website that opens in its own window, without ads.")
        return _("A website that opens in its own window.")
    if app.source == "caramos":
        return _("Comes with CaramOS.")
    return _("Source: %(source)s, about %(size)s.") % {"source": source_label(app.source),
                                                        "size": format_size(app.size_mb)}


def size_text(app: App) -> str:
    """What a row shows at its right: the app's size, or that it is a website (there is nothing to download)."""

    return _("Website") if app.source == "website" else format_size(app.size_mb)


def page_title(text: str) -> Gtk.Label:
    return label(text, "page-title", heading=True)


def section_title(text: str) -> Gtk.Label:
    return label(text, "section-title", heading=True)


def boxed_list() -> Gtk.ListBox:
    listbox = Gtk.ListBox(selection_mode=Gtk.SelectionMode.NONE)
    listbox.add_css_class("boxed-list")
    return listbox


def section(title: str, listbox: Gtk.Widget, *, hint: str = "", description: str | Gtk.Widget = "") -> Gtk.Box:
    """A titled group like libadwaita's PreferencesGroup, as in caramos-looks (Customize): the title (with a hint at the right), an
    optional description, then the list 8px below."""

    box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
    head = Gtk.Box(spacing=12)
    heading = section_title(title)
    heading.set_hexpand(True)
    head.append(heading)
    if hint:
        hint_label = secondary(hint, wrap=False, xalign=1.0)
        hint_label.set_valign(Gtk.Align.BASELINE_FILL)
        heading.set_valign(Gtk.Align.BASELINE_FILL)
        head.append(hint_label)
    box.append(head)
    if description:
        text = paragraph(secondary(description)) if isinstance(description, str) else description
        text.set_margin_top(2)
        box.append(text)
    listbox.set_margin_top(8)
    box.append(listbox)
    return box


def page_box() -> Gtk.Box:
    """The column of a page: 24px from the window edges, 24px between sections."""

    box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=24)
    box.set_margin_top(24)
    box.set_margin_bottom(32)
    box.set_margin_start(24)
    box.set_margin_end(24)
    return box


def clamp(child: Gtk.Widget, width: int = CONTENT_WIDTH, threshold: int | None = None) -> Adw.Clamp:
    """child no wider than width; it starts to narrow below threshold (default: width, but at most TIGHTENING_WIDTH)."""

    if threshold is None:
        threshold = min(width, TIGHTENING_WIDTH)
    widget = Adw.Clamp(maximum_size=width, tightening_threshold=threshold)
    widget.set_child(child)
    return widget


def unavailable_text(name: str, why: str) -> str:
    """Why an app has no Install button (availability.py)."""

    if why == availability.CARAMOS:
        return _("%s is not ready for this version of CaramOS yet. When it is, the Install button comes back "
                 "here.") % name
    if why == availability.RELEASE:
        return _("The App Center does not know yet where to download %s for this version of CaramOS. Update the App "
                 "Center, then look again.") % name
    return _("The software archive of this version of CaramOS does not have %s, so it cannot be installed from "
             "there.") % name


def unavailable_status() -> Gtk.Label:
    """What stands in the place of the Install button then."""

    status = secondary(_("Cannot be installed"), wrap=False, xalign=1.0)
    status.set_valign(Gtk.Align.CENTER)
    return status


def paragraph(text: Gtk.Label) -> Gtk.Label:
    """A label of sentences: it wraps and its lines stay about 80 characters, even in a 1040 px column."""

    text.set_wrap(True)
    text.set_xalign(0)
    text.set_max_width_chars(80)
    text.set_halign(Gtk.Align.START)
    return text


def default_window_size(monitor_width: int, monitor_height: int) -> tuple[int, int]:
    """The window's first size on a monitor: 80% by 85% of it, between 1080x760 and 1600x1000, and never so big that
    it leaves no room for the panel and the title bar."""

    width = min(min(max(round(0.8 * monitor_width), 1080), 1600), monitor_width - 48)
    height = min(min(max(round(0.85 * monitor_height), 760), 1000), monitor_height - 64)
    return width, height


def monitor_size(monitors: Gio.ListModel | None) -> tuple[int, int] | None:
    """The width and height of the first of the display's monitors; None when there is none."""

    monitor = monitors.get_item(0) if monitors is not None else None
    if monitor is None:
        return None
    geometry = monitor.get_geometry()
    return geometry.width, geometry.height


def scrolled(child: Gtk.Widget) -> Gtk.ScrolledWindow:
    window = Gtk.ScrolledWindow(hscrollbar_policy=Gtk.PolicyType.NEVER, vexpand=True)
    window.set_child(child)
    return window
