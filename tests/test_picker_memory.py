"""The app picker remembers what the user unticked (ticket H-1253): it ticked the suggested apps again at every open,
so someone who did not want them unticked them every time. A suggestion the user unticks, or an app they remove, is
kept in ~/.config/caramos-app-center/picker.json and stays unticked; "Untick all" at the top unticks everything; the
site's Find apps is linked under the title."""

from __future__ import annotations

import io
import json
import os
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import display_lock  # noqa: F401 - one test run at a time on this X server (display_lock.py)
from caramos_app_center.catalog import MORE_APPS_URL, load_catalog, parse_catalog
from caramos_app_center.picker_memory import PickerMemory, memory_file, read_unticked
from caramos_app_center.plan import default_selection, suggested_ids

ROOT = Path(__file__).parents[1]
DATA = ROOT / "usr/share/caramos-app-center"
CATALOG = load_catalog(DATA / "catalog.json", DATA / "recipes")


def _catalog_with_suggestions():
    """The shipped catalog with the apps Version 1.0 to 1.5 ticked for a new user (ONLYOFFICE, Chrome, Zalo, the
    Microsoft fonts, VLC). The shipped file ticks nothing since 1.1, but the picker still remembers what a user unticks
    in a catalog that suggests something."""

    data = json.loads((DATA / "catalog.json").read_text(encoding="utf-8"))
    ticked = {"office": ["onlyoffice"], "browser": ["google-chrome"], "chat": ["zalo-full"], "extras": ["ms-fonts"],
              "media": ["vlc"]}
    for step in data["steps"]:
        if step["id"] in ticked:
            step["default"] = ticked[step["id"]]
    next(s for s in data["steps"] if s["id"] == "office").update(choice="single", allow_none=True)
    # Zalo was ticked then, before it asked first as a community build (owner, 2026-12-11): an app that asks is never
    # ticked for the user.
    zalo = next(a for a in data["apps"] if a["id"] == "zalo-full")
    for key in ("community", "warning"):
        zalo.pop(key)
    zalo["source"] = "vendor-appimage"
    return parse_catalog(data, DATA / "recipes")


TICKED = _catalog_with_suggestions()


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


class TempHome(unittest.TestCase):
    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)
        self.file = memory_file({"XDG_CONFIG_HOME": str(self.folder)})

    def saved(self) -> list[str]:
        return json.loads(self.file.read_text(encoding="utf-8"))["unticked"]


class MemoryFileTests(TempHome):
    def test_the_file_is_in_the_accounts_config_folder(self) -> None:
        self.assertEqual(self.folder / "caramos-app-center/picker.json", self.file)
        self.assertEqual(Path("/home/caram/.config/caramos-app-center/picker.json"),
                         memory_file({"HOME": "/home/caram"}))

    def test_a_missing_or_broken_file_means_nothing_was_unticked(self) -> None:
        self.assertEqual(set(), read_unticked(self.file))
        self.file.parent.mkdir(parents=True)
        for text in ("{", "[\"vlc\"]", "{\"unticked\": \"vlc\"}", "null", ""):
            self.file.write_text(text, encoding="utf-8")
            self.assertEqual(set(), PickerMemory(self.file).unticked, text)
        self.file.write_bytes(b"\xff\xfe")
        self.assertEqual(set(), PickerMemory(self.file).unticked)
        self.file.write_text('{"unticked": ["vlc", 3, "", null, "zalo-full"]}', encoding="utf-8")
        self.assertEqual({"vlc", "zalo-full"}, PickerMemory(self.file).unticked)

    def test_unticking_and_ticking_again_are_kept_in_one_step(self) -> None:
        memory = PickerMemory(self.file)
        memory.untick("google-chrome")
        memory.untick("vlc")
        memory.untick("vlc")
        self.assertEqual(["google-chrome", "vlc"], self.saved())
        self.assertEqual({"google-chrome", "vlc"}, PickerMemory(self.file).unticked)
        memory.tick("vlc")
        memory.tick("telegram")   # never unticked: nothing to forget
        self.assertEqual(["google-chrome"], self.saved())
        # Written through a temporary file in the same folder, renamed over the old one: nothing left behind.
        self.assertEqual(["picker.json"], sorted(path.name for path in self.file.parent.iterdir()))

    @unittest.skipIf(os.geteuid() == 0, "root writes anywhere")
    def test_a_folder_that_cannot_be_written_loses_only_the_memory(self) -> None:
        self.file.parent.mkdir(parents=True)
        self.file.parent.chmod(0o500)
        self.addCleanup(self.file.parent.chmod, 0o700)
        memory = PickerMemory(self.file)
        with mock.patch("sys.stderr", new_callable=io.StringIO) as stderr:
            memory.untick("vlc")
        self.assertEqual({"vlc"}, memory.unticked)   # still kept while the App Center runs
        self.assertFalse(self.file.exists())
        self.assertIn("could not keep the picker's choices", stderr.getvalue())

    def test_without_a_file_nothing_is_written(self) -> None:
        memory = PickerMemory()
        memory.untick("vlc")
        self.assertEqual({"vlc"}, memory.unticked)
        self.assertEqual([], list(self.folder.iterdir()))


class SelectionTests(unittest.TestCase):
    def test_the_shipped_catalog_suggests_nothing(self) -> None:
        self.assertEqual(set(), suggested_ids(CATALOG))
        self.assertEqual({step.id: set() for step in CATALOG.steps}, default_selection(CATALOG, set()))

    def test_the_suggestions_are_the_steps_defaults(self) -> None:
        suggested = suggested_ids(TICKED)
        self.assertIn("google-chrome", suggested)
        self.assertNotIn("telegram", suggested)
        self.assertEqual(suggested, {app_id for selection in default_selection(TICKED, set()).values()
                                     for app_id in selection})

    def test_an_unticked_suggestion_is_left_out(self) -> None:
        selection = default_selection(TICKED, set(), {"google-chrome", "onlyoffice"})
        self.assertEqual(set(), selection["browser"])
        self.assertEqual(set(), selection["office"])
        self.assertEqual({"zalo-full"}, selection["chat"])
        self.assertEqual({"zalo-full", "ms-fonts", "vlc"},
                         {app_id for chosen in selection.values() for app_id in chosen})


@unittest.skipUnless(GTK, "needs GTK 4 and libadwaita with a display")
class PickerTests(TempHome):
    def widgets(self, widget, kind):
        found = []
        child = widget.get_first_child()
        while child is not None:
            if isinstance(child, kind):
                found.append(child)
            found += self.widgets(child, kind)
            child = child.get_next_sibling()
        return found

    def picker(self, installed: set[str] | None = None, **kwargs):
        from caramos_app_center.ui.wizard import WizardView

        return WizardView(TICKED, installed or set(), on_install=lambda ids: None, on_remove=lambda app: None,
                          on_finish=lambda: None, on_later=None, memory=PickerMemory(self.file), **kwargs)

    def choices(self, picker) -> dict:
        from caramos_app_center.ui.rows import ChoiceRow

        return {row.app.id: row for row in self.widgets(picker, ChoiceRow)}

    def not_now(self, picker):
        from caramos_app_center.ui.rows import NoneRow

        return self.widgets(picker, NoneRow)[0]

    def test_an_unticked_suggestion_stays_unticked_at_the_next_open(self) -> None:
        first = self.picker()
        self.assertEqual(["google-chrome", "ms-fonts", "onlyoffice", "vlc", "zalo-full"], sorted(first.selected_ids()))
        self.choices(first)["google-chrome"].activate_choice()
        self.not_now(first).activate_choice()            # the office suite: Not now
        self.choices(first)["telegram"].activate_choice()
        self.choices(first)["telegram"].activate_choice()   # not a suggestion: nothing to remember
        self.assertEqual(["google-chrome", "onlyoffice"], self.saved())

        again = self.picker()
        self.assertEqual(["ms-fonts", "vlc", "zalo-full"], sorted(again.selected_ids()))
        self.assertTrue(self.not_now(again).check.get_active())
        self.assertFalse(self.choices(again)["google-chrome"].check.get_active())
        # Ticking it again forgets it.
        self.choices(again)["google-chrome"].activate_choice()
        self.assertEqual(["onlyoffice"], self.saved())
        self.assertIn("google-chrome", self.picker().selected_ids())

    def test_untick_all_unticks_everything_and_remembers_the_suggestions(self) -> None:
        picker = self.picker({"vlc"})
        self.choices(picker)["telegram"].activate_choice()
        self.assertTrue(picker.untick_button.get_sensitive())
        with mock.patch.dict(os.environ, {"LANGUAGE": "en_US:en"}):
            picker.untick_button.emit("clicked")
            self.assertEqual("Done", picker.install_button.get_label())
        self.assertEqual([], picker.selected_ids())
        self.assertTrue(self.not_now(picker).check.get_active())
        self.assertFalse(picker.untick_button.get_sensitive())
        # The suggestions that were ticked (VLC is installed, Telegram was the user's own pick).
        self.assertEqual(["google-chrome", "ms-fonts", "onlyoffice", "zalo-full"], self.saved())

        again = self.picker()
        self.assertEqual(["vlc"], again.selected_ids())   # removed since, it was never unticked
        self.choices(again)["vlc"].activate_choice()
        self.assertEqual([], again.selected_ids())
        self.assertFalse(again.untick_button.get_sensitive())

    def test_find_other_apps_is_under_the_title_and_the_site_is_no_longer_linked(self) -> None:
        from gi.repository import Gtk

        with mock.patch.dict(os.environ, {"LANGUAGE": "en_US:en"}):
            picker = self.picker()
            texts = [label.get_label() for label in self.widgets(picker, Gtk.Label)]
            buttons = [button.get_label() for button in self.widgets(picker, Gtk.Button)]
        self.assertIn("Find other apps", buttons)
        self.assertFalse(any(MORE_APPS_URL in text for text in texts), texts)   # the site has its own place now
        po = (ROOT / "po/caramos-app-center/vi.po").read_text(encoding="utf-8")
        self.assertIn('msgid "Find other apps"\nmsgstr "Tìm ứng dụng khác"', po)
        self.assertIn('msgid "Untick all"\nmsgstr "Bỏ chọn tất cả"', po)

    def test_choices_given_after_a_removal_win_over_the_memory(self) -> None:
        PickerMemory(self.file).untick("google-chrome")
        picker = self.picker(selection={"browser": {"google-chrome"}})
        self.assertEqual(["google-chrome"], picker.selected_ids())

    def test_removing_a_suggested_app_keeps_it_unticked(self) -> None:
        from gi.repository import Adw

        from caramos_app_center.ui import window

        removed, shown = [], []
        stub = SimpleNamespace(catalog=TICKED, picker_memory=PickerMemory(self.file), _busy=lambda: False)
        stub._remember_removed = lambda app: window.MainWindow._remember_removed(stub, app)
        with mock.patch.object(Adw.AlertDialog, "present", lambda dialog, parent: shown.append(dialog)):
            for app_id, response in (("zalo-full", "cancel"), ("google-chrome", "remove"), ("telegram", "remove")):
                window.MainWindow._confirm_remove(stub, TICKED.app(app_id), lambda app_id=app_id: removed.append(app_id))
                shown[-1].emit("response", response)
        self.assertEqual(["google-chrome", "telegram"], removed)
        self.assertEqual(["google-chrome"], self.saved())     # Telegram is not a suggestion; Zalo was not removed


if __name__ == "__main__":
    unittest.main()
