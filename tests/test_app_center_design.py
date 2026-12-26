"""The App Center looks like part of CaramOS (DESIGN.md in the CaramOS repository): libadwaita's own surfaces with
the forest green accent, the system font in two weights, rows in boxed lists instead of cards and chips, and a
first-run picker whose steps are radio buttons or check boxes."""

from __future__ import annotations

import ast
import json
import os
import re
import unicodedata
import unittest
from pathlib import Path
from unittest import mock

import display_lock  # noqa: F401 - one test run at a time on this X server (display_lock.py)
from caramos_app_center.catalog import load_catalog, parse_catalog

ROOT = Path(__file__).parents[1]
DATA = ROOT / "usr/share/caramos-app-center"
UI = ROOT / "usr/lib/python3/dist-packages/caramos_app_center/ui"
PO = ROOT / "po/caramos-app-center/vi.po"
CATALOG = load_catalog(DATA / "catalog.json", DATA / "recipes")


def single_office_catalog():
    """The shipped catalog with its office step as it was before 1.1: one suite at most (radio buttons), "Not now",
    ONLYOFFICE ticked. The schema keeps these; the shipped file no longer uses them."""

    data = json.loads((DATA / "catalog.json").read_text(encoding="utf-8"))
    next(step for step in data["steps"] if step["id"] == "office").update(
        choice="single", allow_none=True, default=["onlyoffice"])
    return parse_catalog(data, DATA / "recipes")
# The UI files that build status pages, the one place for pill buttons (DESIGN.md).
STATUS_PAGE_FILES = ("window.py", "search.py", "installed.py", "updates.py", "applist_page.py",
                     "filepage.py")   # filepage.py: the page of a file that cannot be read
# The UI files App Center 0.7.3 had. Every file added since then keeps to the style classes of DESIGN.md below.
UI_0_7_3 = {"__init__.py", "app.py", "common.py", "detail.py", "install.py", "linkpage.py", "rows.py", "warning.py",
            "window.py", "windowspage.py", "wizard.py"}
# libadwaita's classes DESIGN.md uses. Besides these: the classes style.css styles, "app-icon" (a hook without a rule),
# "property" (the fact rows of an installed entry's page) and "rich-list" (the libraries list); "card" only frames the
# libraries list (installed.py), drawn as a boxed list by style.css; "pill" only on status pages (rulings R72, R58).
DESIGN_CLASSES = {"tinted", "suggested-action", "destructive-action", "flat", "dim-label", "success", "error",
                  "monospace", "navigation-sidebar", "boxed-list", "heading", "caption", "paragraph", "secondary-text",
                  "title-1", "title-2", "title-3", "title-4", "pill"}
OTHER_CLASSES = {"app-icon", "property", "rich-list"}
# DESIGN.md and spec 7.6: words a person is never told outside the collapsed "Chi tiết" (Details) part.
TECHNICAL_WORDS = re.compile(unicodedata.normalize(
    "NFC", r"\b(gói|ppa|systemd|units?|daemons?|dependenc(?:y|ies)|migrations?|repositor(?:y|ies))\b"), re.IGNORECASE)
# The messages shown only inside a collapsed Details part, where the technical words may be.
DETAILS_ALLOWED = {
    "Packages: %s",          # Details of an installed entry's page (rowmodel.details_lines) and of the removal dialog
    "Flatpak: %s",           # the same two Details parts
    "AppImage file: %s",     # the same two Details parts
    "Units: %s",             # Details of an installed entry's page
    "Autostart files: %s",   # Details of an installed entry's page
    "Menu launcher: %s",     # Details of the removal dialog of an AppImage in the home folder (plural: launchers)
}
# Words the spec gives (spec 7.4 to 7.10), and one name for each action through its whole flow (spec 7.6).
SPEC_COPY = {
    "The computer still updates itself in the background, as before. Here you update right away, without waiting.":
        "Máy vẫn tự cập nhật ngầm như trước. Ở đây bạn cập nhật ngay, không phải chờ.",
    "The software list is more than a day old. Refreshing it needs the administrator password.":
        "Danh sách phần mềm đã cũ hơn một ngày. Làm mới cần mật khẩu quản trị.",
    "Needed by the system": "Cần cho hệ thống",
    "Runs in the background, no window": "Chạy ngầm, không có cửa sổ",
    "This service runs in the background, without a window. You use it through a web browser, another app, or its "
    "configuration files.":
        "Dịch vụ này chạy ngầm, không có cửa sổ. Bạn dùng nó qua trình duyệt, qua ứng dụng khác, hoặc qua tệp cấu hình.",
    "This file is not a CaramOS app backup": "Tệp này không phải bản sao lưu ứng dụng của CaramOS",
    "Removing %s would also remove %s, which CaramOS needs to run. The App Center removes nothing, and the computer "
    "stays as it is.": "Gỡ %s sẽ kéo theo %s, phần CaramOS cần để chạy. App Center không gỡ, máy không thay đổi gì.",
    "%s was added by a CaramOS update. A later update may install it again.":
        "%s do CaramOS thêm qua bản cập nhật. Một bản cập nhật sau có thể cài lại nó.",
    "Wait until the current job is done": "Chờ việc đang làm xong",
    "Install": "Cài đặt", "Installing…": "Đang cài…", "Installed": "Đã cài",
    "Update": "Cập nhật", "Updating…": "Đang cập nhật…", "Updated %s.": "Đã cập nhật %s.",
    "Remove": "Gỡ", "Removing…": "Đang gỡ…", "Removed": "Đã gỡ",
    "Reinstall": "Cài lại", "Reinstalling…": "Đang cài lại…", "Reinstalled %s.": "Đã cài lại %s.",
}


def po_messages(path: Path) -> list[tuple[str, list[str], set[str]]]:
    """Each message of a .po file: its msgid, its translations (every plural form) and the files that use it."""

    messages, files, fields, field = [], set(), {}, ""
    for line in path.read_text(encoding="utf-8").splitlines() + [""]:
        if line.startswith("#:"):
            files.update(ref.rsplit(":", 1)[0].rsplit("/", 1)[-1] for ref in line[2:].split())
        elif line.startswith(("msgid ", "msgid_plural ", "msgstr")):
            field, _space, value = line.partition(" ")
            fields[field] = ast.literal_eval(value)
        elif line.startswith('"') and field:
            fields[field] += ast.literal_eval(line)
        elif not line.strip():
            if fields.get("msgid"):
                translations = [unicodedata.normalize("NFC", value) for key, value in fields.items()
                                if key.startswith("msgstr")]
                messages.append((fields["msgid"], translations, files))
            files, fields, field = set(), {}, ""
    return messages


def _callee(node: ast.Call) -> str:
    func = node.func
    return func.id if isinstance(func, ast.Name) else func.attr if isinstance(func, ast.Attribute) else ""


def _strings(node: ast.AST) -> list[str]:
    return [n.value for n in ast.walk(node) if isinstance(n, ast.Constant) and isinstance(n.value, str)]


def style_classes(path: Path) -> list[tuple[str, int]]:
    """The style classes a UI file gives its widgets, each with its line: what it passes to add_css_class, to the
    css_classes property, to common.label(text, *classes), and to its own helpers whose parameter reaches
    add_css_class (the style of `_button(text, style, …)`). A style made elsewhere (rowmodel's) is checked there."""

    tree = ast.parse(path.read_text(encoding="utf-8"))
    helpers = {"label": (1, True)}   # name: (position of the style parameter, or of the first of *styles; *styles)
    for func in ast.walk(tree):
        if not isinstance(func, ast.FunctionDef):
            continue
        params = [arg.arg for arg in func.args.args if arg.arg not in ("self", "cls")]
        star = func.args.vararg.arg if func.args.vararg else ""
        for call in ast.walk(func):
            if isinstance(call, ast.Call) and _callee(call) == "add_css_class" and call.args:
                for name in (n.id for n in ast.walk(call.args[0]) if isinstance(n, ast.Name)):
                    if name == star:
                        helpers[func.name] = (len(params), True)
                    elif name in params:
                        helpers[func.name] = (params.index(name), False)
    found = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        values = []
        if _callee(node) == "add_css_class" and node.args:
            values = _strings(node.args[0])
        elif _callee(node) in helpers:
            index, star = helpers[_callee(node)]
            values = [s for arg in (node.args[index:] if star else node.args[index:index + 1]) for s in _strings(arg)]
        values += [s for keyword in node.keywords if keyword.arg == "css_classes" for s in _strings(keyword.value)]
        found += [(value, node.lineno) for value in values]
    return found


def stylesheet_classes() -> set[str]:
    css = re.sub(r"/\*.*?\*/", "", (DATA / "style.css").read_text(encoding="utf-8"), flags=re.DOTALL)
    return set(re.findall(r"\.([a-z][a-z0-9-]*)", css))


def _gtk() -> bool:
    try:
        import gi

        gi.require_version("Gtk", "4.0")
        gi.require_version("Adw", "1")
        from gi.repository import Adw, Gdk, Gtk
    except (ImportError, ValueError):
        return False
    if not Gtk.init_check() or Gdk.Display.get_default() is None:
        return False
    Adw.init()
    return True


GTK = _gtk()


class StylesheetTests(unittest.TestCase):
    def colors(self, name: str) -> dict[str, str]:
        return dict(re.findall(r"@define-color\s+(\w+)\s+([^;]+);", (DATA / name).read_text(encoding="utf-8")))

    def test_system_accent_and_no_colours_of_its_own(self) -> None:
        # Owner 2026-12-11: every CaramOS app like Tùy biến (caramos-looks), which keeps libadwaita's colours: the
        # system's accent, grey buttons and sidebar, no orange mark. Only the thin line of the lists is its own.
        for name in ("style.css", "style-dark.css"):
            self.assertEqual({"caramos_line_color"}, set(self.colors(name)), name)
            text = (DATA / name).read_text(encoding="utf-8")
            for gone in ("section-mark", "button.tinted", "navigation-sidebar"):
                self.assertNotIn(gone, text, name)

    def test_system_font_in_two_weights_without_decoration(self) -> None:
        for name in ("style.css", "style-dark.css"):
            text = (DATA / name).read_text(encoding="utf-8")
            self.assertNotIn("font-family", text)
            self.assertNotIn("gradient", text)
            self.assertLessEqual(set(re.findall(r"font-weight:\s*([^;]+);", text)), {"600", "inherit"})
            self.assertNotRegex(text, r"(?m)^\s*(headerbar|window)\s*[{,]")
            for shadow in re.findall(r"box-shadow:\s*([^;]+);", text):
                self.assertEqual("0 0 0 1px @caramos_line_color", shadow, "lists get a thin line, nothing gets a shadow")

    def test_a_tile_is_tinted_under_the_pointer(self) -> None:
        # A tile opens the app's page, like an activatable row: the same faint tint over its card, no shadow.
        css = re.sub(r"/\*.*?\*/", "", (DATA / "style.css").read_text(encoding="utf-8"), flags=re.DOTALL)
        hover = re.search(r"flowboxchild\.app-tile:hover\s*\{([^}]*)\}", css)
        self.assertIsNotNone(hover)
        self.assertEqual("background-image: image(alpha(currentColor, 0.03));", " ".join(hover.group(1).split()))


class SourceTests(unittest.TestCase):
    def test_rows_instead_of_cards_chips_and_badges(self) -> None:
        for path in sorted(UI.glob("*.py")):
            text = path.read_text(encoding="utf-8")
            for word in ('"badge"', '"chip"', '"hero', '-card"', '"section-number"'):
                self.assertNotIn(word, text, path.name)

    def test_pill_buttons_only_on_status_pages(self) -> None:
        for path in sorted(UI.glob("*.py")):
            if path.name not in STATUS_PAGE_FILES:
                self.assertNotIn('"pill"', path.read_text(encoding="utf-8"), path.name)

    def test_sizes_are_words_not_joined_with_dots(self) -> None:
        po = PO.read_text(encoding="utf-8")
        self.assertNotIn(" · ", po)
        # Nor joined in the code: the backups in the account and the rows of Ask for an app were (VM check 13/12).
        for path in sorted(UI.glob("*.py")):
            self.assertNotIn('" · "', path.read_text(encoding="utf-8"), path.name)
        self.assertIn('msgstr "Từ Flathub, khoảng %s."', po)

    def test_words_the_owner_turned_down(self) -> None:
        # Owner 12/12: "máy này" says nothing (máy bạn, or just máy); the icons sit on the taskbar (thanh tác vụ), not
        # in a "khay hệ thống".
        banned = re.compile(r"(?i)\bmáy này\b|\bkhay hệ thống\b")
        for msgid, translations, _files in po_messages(PO):
            for text in translations:
                self.assertNotRegex(unicodedata.normalize("NFC", text), banned, msgid)
        for name in ("catalog.json", "classify.json", "explain.json"):
            self.assertNotRegex(unicodedata.normalize("NFC", (DATA / name).read_text(encoding="utf-8")), banned, name)

    def test_new_strings_follow_design(self) -> None:
        messages = po_messages(PO)
        translated = {msgid: translations for msgid, translations, _files in messages}
        with self.subTest("no dot-joined text, no technical words outside Details"):
            self.assertLessEqual(DETAILS_ALLOWED, set(translated), "a message of DETAILS_ALLOWED is gone")
            for msgid, translations in translated.items():
                for text in translations:
                    self.assertNotIn("·", text, msgid)
                    if msgid not in DETAILS_ALLOWED:
                        self.assertNotRegex(text, TECHNICAL_WORDS, msgid)
            names = json.loads((DATA / "classify.json").read_text(encoding="utf-8"))["names"]
            explained = json.loads((DATA / "explain.json").read_text(encoding="utf-8"))["entries"]
            for key, text in [*((k, v["vi"]) for k, v in names.items()), *((k, v["vi"]) for k, v in explained.items())]:
                self.assertNotIn("·", text, key)
                self.assertNotRegex(unicodedata.normalize("NFC", text), TECHNICAL_WORDS, key)
        with self.subTest("the spec's words, one name for each action"):
            for msgid, words in SPEC_COPY.items():
                self.assertEqual([words], translated.get(msgid), msgid)
        with self.subTest('"tệp", not "file"'):
            # Ruling R71: the .exe and .msi page (windowspage.py, released in 0.6.0) keeps its "file cài".
            for msgid, translations, files in messages:
                if files - {"windowspage.py"}:
                    for text in translations:
                        self.assertNotRegex(text, r"(?i)\bfile\b", msgid)
        with self.subTest("style classes of the files added since 0.7.3"):
            allowed = DESIGN_CLASSES | (stylesheet_classes() - {"card"}) | OTHER_CLASSES
            new_files = sorted(path for path in UI.glob("*.py") if path.name not in UI_0_7_3)
            self.assertIn("installed.py", [path.name for path in new_files])
            for path in new_files:
                for value, line in style_classes(path):
                    where = f"{path.name}:{line}: {value}"
                    if value == "card":
                        self.assertEqual("installed.py", path.name, where)
                    elif value == "pill":
                        self.assertIn(path.name, STATUS_PAGE_FILES, where)
                    else:
                        self.assertIn(value, allowed, where)
            # The styles rowmodel hands the pages: the buttons of a row and the colour of a service's state.
            from caramos_app_center import rowmodel

            made = [*rowmodel._STYLES.values(), *(rowmodel.unit_status(state)[1] for state in ("active", "failed", ""))]
            self.assertLessEqual(set(made), allowed)

    def test_search_ignores_vietnamese_accents(self) -> None:
        from caramos_app_center.texts import fold

        needle = fold("trinh duyet")
        vietnamese = {"LANGUAGE": "vi_VN:vi"}
        found = {app.id for app in CATALOG.apps.values()
                 if needle in fold(app.name) or needle in fold(app.summary_text(vietnamese))}
        self.assertLessEqual({"google-chrome", "coccoc", "microsoft-edge", "brave", "firefox"}, found)


@unittest.skipUnless(GTK, "needs GTK 4 and libadwaita with a display")
class WidgetTests(unittest.TestCase):
    def test_the_stylesheets_parse(self) -> None:
        from gi.repository import Gtk

        for name in ("style.css", "style-dark.css"):
            errors: list[str] = []
            provider = Gtk.CssProvider()
            provider.connect("parsing-error",
                             lambda _provider, section, error: errors.append(f"{section.to_string()}: {error.message}"))
            provider.load_from_path(str(DATA / name))
            self.assertEqual([], errors, name)

    def rows(self, widget, kind):
        found = []
        child = widget.get_first_child()
        while child is not None:
            if isinstance(child, kind):
                found.append(child)
            found += self.rows(child, kind)
            child = child.get_next_sibling()
        return found

    def picker(self, installed: set[str], catalog=CATALOG):
        from caramos_app_center.ui.wizard import WizardView

        return WizardView(catalog, installed, on_install=lambda ids: None, on_remove=lambda app: None,
                          on_finish=lambda: None, on_later=None)

    def test_the_picker_offers_only_check_boxes_and_installed_rows_with_nothing_ticked(self) -> None:
        from caramos_app_center.ui.rows import ChoiceRow, InstalledRow, NoneRow

        picker = self.picker({"firefox", "vlc"})
        choices = {row.app.id: row for row in self.rows(picker, ChoiceRow)}
        installed = {row.app.id for row in self.rows(picker, InstalledRow)}
        self.assertEqual({"firefox", "vlc"}, installed)
        self.assertNotIn("vlc", choices)
        self.assertFalse(any(row.single for row in choices.values()))   # every step takes any number
        self.assertEqual(0, len(self.rows(picker, NoneRow)))             # so there is no "Not now"
        self.assertEqual([], picker.selected_ids())                      # and nothing is ticked

    def test_a_single_choice_step_offers_radio_buttons_and_not_now(self) -> None:
        from caramos_app_center.ui.rows import ChoiceRow, NoneRow

        picker = self.picker(set(), single_office_catalog())
        choices = {row.app.id: row for row in self.rows(picker, ChoiceRow)}
        self.assertTrue(choices["onlyoffice"].single and not choices["telegram"].single)
        self.assertEqual(1, len(self.rows(picker, NoneRow)))   # the office suite step can be left out
        self.assertEqual(["onlyoffice"], sorted(picker.selected_ids()))

    def test_activating_a_row_picks_its_app(self) -> None:
        from caramos_app_center.ui.rows import ChoiceRow

        picker = self.picker(set())
        choices = {row.app.id: row for row in self.rows(picker, ChoiceRow)}
        choices["libreoffice"].activate_choice()
        choices["wps-office"].activate_choice()
        choices["telegram"].activate_choice()
        choices["telegram"].activate_choice()       # a check box flips
        choices["google-chrome"].activate_choice()
        self.assertEqual(["google-chrome", "libreoffice", "wps-office"], sorted(picker.selected_ids()))
        self.assertIn("3", picker.install_button.get_label())

    def test_activating_a_radio_row_picks_its_app_and_stays_on(self) -> None:
        from caramos_app_center.ui.rows import ChoiceRow

        picker = self.picker(set(), single_office_catalog())
        choices = {row.app.id: row for row in self.rows(picker, ChoiceRow)}
        choices["libreoffice"].activate_choice()
        choices["libreoffice"].activate_choice()   # a radio button stays on
        choices["telegram"].activate_choice()
        self.assertEqual(["libreoffice", "telegram"], sorted(picker.selected_ids()))

    def groups(self, picker) -> dict:
        from gi.repository import Adw

        return dict(zip((step.id for step in CATALOG.steps), self.rows(picker, Adw.ExpanderRow)))

    def test_every_step_is_a_folded_group_with_a_summary(self) -> None:
        from caramos_app_center.plan import group_summary

        with mock.patch.dict(os.environ, {"LANGUAGE": "en_US:en"}):
            picker = self.picker({"firefox"})
        groups = self.groups(picker)
        self.assertEqual([step.id for step in CATALOG.steps], list(groups))
        for step in CATALOG.steps:
            group = groups[step.id]
            self.assertFalse(group.get_expanded(), step.id)
            self.assertEqual(step.title["en"], group.get_title())
            self.assertFalse(group.get_use_markup(), step.id)   # catalog text, never read as markup
            self.assertEqual(0, group.get_title_lines())     # they wrap at 720 px
            self.assertEqual(0, group.get_subtitle_lines())
            installed = sum(1 for app_id in step.apps if app_id == "firefox" or CATALOG.app(app_id).preinstalled)
            self.assertEqual(group_summary(len(step.apps), 0, installed), group.get_subtitle())
        self.assertEqual(set(), picker.expanded_steps())

    def test_the_picker_has_no_radio_buttons_and_no_not_now_row(self) -> None:
        from gi.repository import Gtk

        from caramos_app_center.ui.rows import NoneRow

        picker = self.picker(set())
        checks = self.rows(picker, Gtk.CheckButton)
        self.assertTrue(checks)
        self.assertFalse(any(check.has_css_class("radio") for check in checks))   # a grouped button is a radio
        self.assertEqual([], self.rows(picker, NoneRow))

    def test_activating_an_app_row_in_an_open_group_ticks_it_and_the_summary_follows(self) -> None:
        from caramos_app_center.ui.rows import ChoiceRow

        with mock.patch.dict(os.environ, {"LANGUAGE": "en_US:en"}):
            picker = self.picker(set())
        from gi.repository import Gtk

        window = Gtk.Window(child=picker)    # a row asks its window for the focus when it is activated
        self.addCleanup(window.destroy)
        office = self.groups(picker)["office"]
        office.set_expanded(True)
        choices = {row.app.id: row for row in self.rows(office, ChoiceRow)}
        choices["libreoffice"].activate()                       # what a click on the row does
        self.assertTrue(choices["libreoffice"].check.get_active())
        self.assertEqual(["libreoffice"], picker.selected_ids())
        self.assertTrue(office.get_subtitle().endswith(", 1 selected"), office.get_subtitle())
        choices["libreoffice"].activate()
        self.assertFalse(office.get_subtitle().endswith("selected"), office.get_subtitle())

    def labels_of(self, widget) -> list[str]:
        from gi.repository import Gtk

        return [label.get_label() for label in self.rows(widget, Gtk.Label)]

    def test_suggestions_say_less(self) -> None:
        from caramos_app_center.ui.rows import ChoiceRow

        with mock.patch.dict(os.environ, {"LANGUAGE": "en_US:en"}):
            picker = self.picker(set())
            choices = {row.app.id: row for row in self.rows(picker, ChoiceRow)}
            choices["turbowarp"].activate_choice()   # an app from Flathub
            choices["libreoffice"].activate_choice()
            for group in self.groups(picker).values():
                group.set_expanded(True)
            labels = self.labels_of(picker)
        self.assertIn("Pick the apps you need", labels)
        self.assertTrue(any(label == "Find other apps" for label in self.button_labels(picker)))
        for text in ("in the background", "Recommended for most people.", "Find more on", "See more", "Includes ",
                     "Need another app?", "find the app you need"):
            self.assertFalse(any(text in label for label in labels), (text, labels))

    def button_labels(self, widget) -> list[str]:
        from gi.repository import Gtk

        return [button.get_label() for button in self.rows(widget, Gtk.Button) if button.get_label()]

    def test_live_session_warning_stays(self) -> None:
        with mock.patch.dict(os.environ, {"LANGUAGE": "en_US:en"}), \
                mock.patch("caramos_app_center.firstrun.is_live_session", return_value=True):
            picker = self.picker(set())
            labels = self.labels_of(picker)
        self.assertTrue(any("You are trying CaramOS from the USB" in label for label in labels), labels)

    def test_find_other_apps_calls_on_find(self) -> None:
        from gi.repository import Gtk

        from caramos_app_center.ui.wizard import WizardView

        calls: list[str] = []
        with mock.patch.dict(os.environ, {"LANGUAGE": "en_US:en"}):
            picker = WizardView(CATALOG, set(), on_install=lambda ids: None, on_remove=lambda app: None,
                                on_finish=lambda: None, on_later=None, on_find=lambda: calls.append("find"))
        button = next(b for b in self.rows(picker, Gtk.Button) if b.get_label() == "Find other apps")
        button.emit("clicked")
        self.assertEqual(["find"], calls)

    def test_a_group_opens_when_asked_and_the_picker_says_which_are_open(self) -> None:
        from caramos_app_center.ui.wizard import WizardView

        picker = WizardView(CATALOG, set(), on_install=lambda ids: None, on_remove=lambda app: None,
                            on_finish=lambda: None, on_later=None, expanded={"office"})
        self.assertEqual({"office"}, picker.expanded_steps())
        self.assertEqual(["office"], [step_id for step_id, group in self.groups(picker).items()
                                      if group.get_expanded()])
        self.groups(picker)["browser"].set_expanded(True)
        self.assertEqual({"office", "browser"}, picker.expanded_steps())

    def test_untick_all_unticks_inside_closed_groups(self) -> None:
        from caramos_app_center.ui.rows import ChoiceRow

        picker = self.picker(set())
        groups = self.groups(picker)
        plain = {step_id: group.get_subtitle() for step_id, group in groups.items()}
        choices = {row.app.id: row for row in self.rows(picker, ChoiceRow)}
        for app_id in ("libreoffice", "telegram", "google-chrome"):
            choices[app_id].activate_choice()
        self.assertEqual(3, len(picker.selected_ids()))
        self.assertEqual(set(), picker.expanded_steps())
        self.assertTrue(groups["office"].get_subtitle().endswith(", 1 selected"), groups["office"].get_subtitle())
        picker.untick_button.emit("clicked")
        self.assertEqual([], picker.selected_ids())
        self.assertFalse(any(row.check.get_active() for row in choices.values()))
        # The folded groups say the plain count again.
        self.assertEqual(plain, {step_id: group.get_subtitle() for step_id, group in groups.items()})
        self.assertFalse(any("selected" in text for text in plain.values()))
        self.assertEqual(["Untick every app you ticked."], [picker.untick_button.get_tooltip_text()])

    def test_where_an_app_comes_from_reads_as_a_sentence(self) -> None:
        from caramos_app_center.plan import format_size
        from caramos_app_center.ui.common import source_sentence

        for app in CATALOG.apps.values():
            sentence = source_sentence(app)
            self.assertTrue(sentence.endswith("."), sentence)
            if app.source == "website":
                self.assertNotIn("MB", sentence)   # a website: nothing to download
                self.assertIn("browser" if not app.web_window else "own window", sentence)
            elif not app.preinstalled:
                self.assertIn(format_size(app.size_mb), sentence)

    def test_every_app_has_a_source_label_on_its_tile(self) -> None:
        # Owner, 2026-12-11: every app says where it is installed from, so an app from a developer's .deb or a community
        # build is never taken for a Flathub app.
        from caramos_app_center.catalog import RECIPE_SOURCES
        from caramos_app_center.ui.common import source_label
        from caramos_app_center.ui.tiles import catalog_tile

        for source in (*RECIPE_SOURCES, "flathub", "caramos", "community", "website"):
            self.assertTrue(source_label(source), source)
        with mock.patch.dict(os.environ, {"LANGUAGE": "en_US:en"}):
            tiles = {app_id: catalog_tile(CATALOG.app(app_id), installed=False, job=None, on_open=lambda app: None,
                                          on_install=lambda app: None)
                     for app_id in ("chitup-office", "zalo-full", "telegram", "coccoc")}
            self.assertIn("Source: The developer's AppImage", self.labels(tiles["chitup-office"]))
            self.assertIn("Source: Community build, not the developer's", self.labels(tiles["zalo-full"]))
            self.assertIn("Source: Flathub", self.labels(tiles["telegram"]))
            self.assertIn("Source: The developer's apt repository", self.labels(tiles["coccoc"]))

    def labels(self, widget) -> list[str]:
        from gi.repository import Gtk

        return [label.get_label() for label in self.rows(widget, Gtk.Label)]

    def test_a_website_row_says_website_instead_of_a_size(self) -> None:
        from caramos_app_center.plan import format_size
        from caramos_app_center.ui.rows import ChoiceRow

        with mock.patch.dict(os.environ, {"LANGUAGE": "en_US:en"}):
            choices = {row.app.id: row for row in self.rows(self.picker(set()), ChoiceRow)}
            size = format_size(CATALOG.app("klickety").size_mb)
        self.assertIn("Website", self.labels(choices["thecolor"]))
        self.assertIn(size, self.labels(choices["klickety"]))

    def test_ticking_an_app_with_a_warning_asks_first(self) -> None:
        # The digital signature tools CaramOS did not make: Cancel / Learn more / Install before they are ticked
        # (ui/warning.py); a test answers instead of the dialog.
        from caramos_app_center.ui.rows import ChoiceRow
        from caramos_app_center.ui.wizard import WizardView

        asked, answers, agreed = [], [], set()

        def ask(parent, app, on_answer):
            asked.append(app.id)
            on_answer(answers.pop(0))

        picker = WizardView(CATALOG, set(), on_install=lambda ids: None, on_remove=lambda app: None,
                            on_finish=lambda: None, on_later=None, agreed=agreed, ask=ask)
        choices = {row.app.id: row for row in self.rows(picker, ChoiceRow)}
        answers.append(False)                   # Cancel or Learn more
        choices["ky-so-da-nang"].activate_choice()
        self.assertEqual(["ky-so-da-nang"], asked)
        self.assertFalse(choices["ky-so-da-nang"].check.get_active())
        self.assertNotIn("ky-so-da-nang", picker.selected_ids())
        answers.append(True)                    # Install
        choices["ky-so-da-nang"].activate_choice()
        self.assertTrue(choices["ky-so-da-nang"].check.get_active())
        self.assertIn("ky-so-da-nang", picker.selected_ids())
        self.assertEqual({"ky-so-da-nang"}, agreed)
        choices["ky-so-da-nang"].activate_choice()
        choices["ky-so-da-nang"].activate_choice()   # once agreed, it does not ask again
        choices["caramos-ky-so"].activate_choice()   # CaramOS's own entry asks nothing
        self.assertEqual(["ky-so-da-nang", "ky-so-da-nang"], asked)
        self.assertLessEqual({"ky-so-da-nang", "caramos-ky-so"}, set(picker.selected_ids()))

        # A picker built again keeps an agreed choice and drops one that was never agreed to.
        again = WizardView(CATALOG, set(), on_install=lambda ids: None, on_remove=lambda app: None,
                           on_finish=lambda: None, on_later=None, agreed=agreed, ask=ask,
                           selection={"signing": {"ky-so-da-nang", "vgca-xeonline"}})
        self.assertEqual(["ky-so-da-nang"], [app_id for app_id in again.selected_ids() if app_id != "caramos-ky-so"
                                              and CATALOG.app(app_id).category == "signing"])

    def test_the_signing_step_links_to_the_caramos_page(self) -> None:
        from caramos_app_center.ui.wizard import WizardView

        with mock.patch.dict(os.environ, {"LANGUAGE": "vi_VN:vi"}):
            picker = WizardView(CATALOG, set(), on_install=lambda ids: None, on_remove=lambda app: None,
                                on_finish=lambda: None, on_later=None)
        link = next(text for text in self.labels(picker) if "chu-ky-so" in text)
        self.assertIn('href="https://caramos.vietnamlinuxfamily.net/chu-ky-so/"', link)
        self.assertIn("Tìm hiểu về chữ ký số trên CaramOS", link)
        self.assertNotIn("category=office", link)

    def test_the_warning_dialog_answers(self) -> None:
        from caramos_app_center.ui import warning

        self.assertTrue(warning.goes_ahead(warning.INSTALL))
        for response in (warning.CANCEL, warning.LEARN_MORE, "close", ""):
            self.assertFalse(warning.goes_ahead(response), response)
        app = CATALOG.app("vgca-xeonline")
        self.assertTrue(warning.needs_asking(app, set()))
        self.assertFalse(warning.needs_asking(app, {"vgca-xeonline"}))
        self.assertFalse(warning.needs_asking(CATALOG.app("caramos-ky-so"), set()))
        with mock.patch.dict(os.environ, {"LANGUAGE": "vi_VN:vi"}):
            dialog = warning.warning_dialog(app)
            self.assertEqual("Cài VGCA_XeOnline?", dialog.get_heading())
        self.assertEqual(warning.LEARN_MORE, dialog.get_default_response())
        for app_id in warning.ENTER_INSTALLS:   # Zalo and LINE: Enter does what the person asked for
            everyday = warning.warning_dialog(CATALOG.app(app_id))
            self.assertEqual((warning.INSTALL, warning.CANCEL),
                             (everyday.get_default_response(), everyday.get_close_response()))
        self.assertEqual(warning.CANCEL, dialog.get_close_response())
        self.assertTrue(dialog.has_response(warning.INSTALL))
        text = " ".join(self.labels(dialog.get_extra_child()))
        self.assertIn("token có thể bị khóa", text)

    def test_a_refused_removal_says_why_in_full_without_asking_for_help(self) -> None:
        # The helper refuses to remove an app while other software needs its packages (code needed-by; the stand-in is
        # the "Hỗ trợ USB token" entry of App Center 0.4, whose packages Ký số đa năng needs): a dialog with the whole
        # sentence and Close, instead of a toast that cuts it off and offers Ask for help.
        from dataclasses import replace
        from types import SimpleNamespace

        from gi.repository import Adw

        from caramos_app_center.ui import window

        reason = ("Other software on this computer needs it: Ký số đa năng, VGCA_XeOnline. Remove that software "
                  "first.")
        app = replace(CATALOG.app("caramos-ky-so"), id="usb-token", name="Hỗ trợ USB token")
        toasts, shown = [], []
        stub = SimpleNamespace(last_codes={"usb-token": "needed-by"}, toasts=SimpleNamespace(add_toast=toasts.append),
                               _result_toast=lambda app_, action, results: ("toast", app_.id, action))
        with mock.patch.object(Adw.AlertDialog, "present", lambda dialog, parent: shown.append(dialog)):
            window.MainWindow._report_change(stub, app, "remove", {"usb-token": (False, reason)})
            self.assertEqual([], toasts)
            dialog = shown[0]
            self.assertEqual(reason, dialog.get_body())
            self.assertTrue(dialog.get_body_use_markup() is False)
            self.assertEqual(["close"], [response for response in ("close", "help", "cancel")
                                         if dialog.has_response(response)])
            self.assertEqual("close", dialog.get_close_response())
            # Any other failure, and a success, stay toasts.
            stub.last_codes = {"usb-token": "broken-packages"}
            window.MainWindow._report_change(stub, app, "remove", {"usb-token": (False, "dpkg")})
            window.MainWindow._report_change(stub, app, "install", {"usb-token": (True, "")})
        self.assertEqual([("toast", "usb-token", "remove"), ("toast", "usb-token", "install")], toasts)
        self.assertEqual(1, len(shown))


if __name__ == "__main__":
    unittest.main()
