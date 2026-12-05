"""The App Center looks like part of CaramOS (DESIGN.md in the CaramOS repository): libadwaita's own surfaces with
the forest green accent, the system font in two weights, rows in boxed lists instead of cards and chips, and a
first-run picker whose steps are radio buttons or check boxes."""

from __future__ import annotations

import os
import re
import unittest
from pathlib import Path
from unittest import mock

from caramos_app_center.catalog import load_catalog

ROOT = Path(__file__).parents[1]
DATA = ROOT / "usr/share/caramos-app-center"
UI = ROOT / "usr/lib/python3/dist-packages/caramos_app_center/ui"
CATALOG = load_catalog(DATA / "catalog.json", DATA / "recipes")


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

    def test_caramos_colours_only_where_design_md_puts_them(self) -> None:
        brand = {"accent_bg_color", "accent_fg_color", "accent_color", "caramos_line_color",
                 # 2/12/2026: light green secondary buttons, the orange mark and the chosen category.
                 "caramos_tint", "caramos_tint_hover", "caramos_tint_active", "caramos_chosen"}
        for name, accent in (("style.css", ("#2b6a44", "#ffffff", "#276140")),
                             ("style-dark.css", ("#3a855a", "#ffffff", "#8ccfa5"))):
            colors = self.colors(name)
            self.assertEqual(accent, (colors["accent_bg_color"], colors["accent_fg_color"], colors["accent_color"]))
            # No header bar, window or card colours of its own: libadwaita's surfaces stay.
            self.assertLessEqual(set(colors), brand | {"caramos_orange"})
        self.assertEqual("#f9a825", self.colors("style.css")["caramos_orange"])   # the logo's orange

    def test_system_font_in_two_weights_without_decoration(self) -> None:
        for name in ("style.css", "style-dark.css"):
            text = (DATA / name).read_text(encoding="utf-8")
            self.assertNotIn("font-family", text)
            self.assertNotIn("gradient", text)
            self.assertLessEqual(set(re.findall(r"font-weight:\s*([^;]+);", text)), {"600", "inherit"})
            self.assertNotRegex(text, r"(?m)^\s*(headerbar|window)\s*[{,]")
            for shadow in re.findall(r"box-shadow:\s*([^;]+);", text):
                self.assertEqual("0 0 0 1px @caramos_line_color", shadow, "lists get a thin line, nothing gets a shadow")


class SourceTests(unittest.TestCase):
    def test_rows_instead_of_cards_chips_and_badges(self) -> None:
        for path in sorted(UI.glob("*.py")):
            text = path.read_text(encoding="utf-8")
            for word in ('"badge"', '"chip"', '"hero', '-card"', '"section-number"'):
                self.assertNotIn(word, text, path.name)

    def test_pill_buttons_only_on_status_pages(self) -> None:
        for path in sorted(UI.glob("*.py")):
            if path.name not in ("window.py", "search.py", "installed.py", "updates.py", "applist_page.py"):   # these build status pages
                self.assertNotIn('"pill"', path.read_text(encoding="utf-8"), path.name)

    def test_sizes_are_words_not_joined_with_dots(self) -> None:
        po = (ROOT / "po/caramos-app-center/vi.po").read_text(encoding="utf-8")
        self.assertNotIn(" · ", po)
        self.assertIn('msgstr "Từ Flathub, khoảng %s."', po)

    def test_search_ignores_vietnamese_accents(self) -> None:
        from caramos_app_center.texts import fold

        needle = fold("trinh duyet")
        vietnamese = {"LANGUAGE": "vi_VN:vi"}
        found = {app.id for app in CATALOG.apps.values()
                 if needle in fold(app.name) or needle in fold(app.summary_text(vietnamese))}
        self.assertLessEqual({"google-chrome", "coccoc", "microsoft-edge", "brave", "firefox"}, found)


@unittest.skipUnless(GTK, "needs GTK 4 and libadwaita with a display")
class WidgetTests(unittest.TestCase):
    def rows(self, widget, kind):
        found = []
        child = widget.get_first_child()
        while child is not None:
            if isinstance(child, kind):
                found.append(child)
            found += self.rows(child, kind)
            child = child.get_next_sibling()
        return found

    def picker(self, installed: set[str]):
        from caramos_app_center.ui.wizard import WizardView

        return WizardView(CATALOG, installed, on_install=lambda ids: None, on_remove=lambda app: None,
                          on_finish=lambda: None, on_later=None)

    def test_the_picker_offers_radio_buttons_check_boxes_and_installed_rows(self) -> None:
        from caramos_app_center.ui.rows import ChoiceRow, InstalledRow, NoneRow

        picker = self.picker({"firefox", "vlc"})
        choices = {row.app.id: row for row in self.rows(picker, ChoiceRow)}
        installed = {row.app.id for row in self.rows(picker, InstalledRow)}
        self.assertEqual({"firefox", "vlc"}, installed)
        self.assertNotIn("vlc", choices)
        self.assertTrue(choices["onlyoffice"].single and not choices["telegram"].single)
        self.assertEqual(1, len(self.rows(picker, NoneRow)))   # the office suite step can be left out
        self.assertEqual(["google-chrome", "ms-fonts", "onlyoffice", "zalo-full"], sorted(picker.selected_ids()))

    def test_activating_a_row_picks_its_app(self) -> None:
        from caramos_app_center.ui.rows import ChoiceRow

        picker = self.picker(set())
        choices = {row.app.id: row for row in self.rows(picker, ChoiceRow)}
        choices["libreoffice"].activate_choice()
        choices["libreoffice"].activate_choice()   # a radio button stays on
        choices["telegram"].activate_choice()
        choices["google-chrome"].activate_choice()  # a check box flips
        self.assertEqual(["libreoffice", "ms-fonts", "telegram", "vlc", "zalo-full"], sorted(picker.selected_ids()))
        self.assertIn("5", picker.install_button.get_label())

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
