"""The words of the catalog's app pages (owner check 13/12): "gói" only for a plan, never for a software package, and
an installed size said in one place (size_mb)."""

from __future__ import annotations

import json
import re
import unittest
from pathlib import Path

from caramos_app_center.catalog import load_catalog, size_words

ROOT = Path(__file__).resolve().parents[1]
DATA = ROOT / "usr/share/caramos-app-center"
RAW = json.loads((DATA / "catalog.json").read_text(encoding="utf-8"))
# What may follow "gói" when it is a plan: a plan's name or what it costs.
PLAN_WORDS = ("miễn phí", "trả phí", "nhiều hơn", "với", "thành viên", "Free", "Pro", "Basic", "Premium", "Community",
              "Business", "Solo", "Team", "Webex", "Copilot", "Claude", "ChatGPT", "Aurum", "Google", "Gemini", "SCORM",
              "Plus", "Ultra", "Enterprise", "Max")
INSTALLED_SIZE = (re.compile(r"(cài xong|sau khi cài|có sẵn: khoảng)[^.;]*?\d+(,\d+)? ?(MB|GB)", re.IGNORECASE),
                  re.compile(r"(takes (about|almost|more than)|about) \d+(\.\d+)? ?(MB|GB)(?! of memory)( once)?( installed)?",
                             re.IGNORECASE))


def texts(value: object):
    if isinstance(value, dict):
        for key, item in value.items():
            if key not in ("en", "keywords", "install", "detect", "website", "icon", "learn_more"):
                yield from texts(item)
    elif isinstance(value, list):
        for item in value:
            yield from texts(item)
    elif isinstance(value, str):
        yield value


class CatalogWordsTests(unittest.TestCase):
    def test_goi_is_a_plan_never_a_package(self) -> None:
        wrong = []
        for app in RAW["apps"]:
            for text in texts({k: v for k, v in app.items() if k not in ("id", "name")}):
                for match in re.finditer(r"(?<!đóng )\b[Gg]ói\b ?(.{0,12})", text):
                    if not match.group(1).startswith(PLAN_WORDS) and match.group(1)[:1] not in (",", ";", ""):
                        wrong.append((app["id"], text))
        self.assertEqual([], wrong)

    def test_an_installed_size_is_written_as_size(self) -> None:
        # Seafile's page said 185 MB and its downsides "about 190 MB": a text says the installed size with {size}.
        wrong = []
        for app in RAW["apps"]:
            for key in ("pros", "cons", "warning"):
                for language in ("vi", "en"):
                    value = app.get(key, {})
                    found = [t for t in texts({language: value.get(language)} if key != "warning" else
                                              {language: [value.get(part, {}).get(language) for part in ("body", "points")]})
                             if t]
                    for text in found:
                        pattern = INSTALLED_SIZE[0] if language == "vi" else INSTALLED_SIZE[1]
                        if pattern.search(text) and "memory" not in text:
                            wrong.append((app["id"], language, text))
        self.assertEqual([], wrong)

    def test_size_is_filled_from_size_mb_in_each_language(self) -> None:
        catalog = load_catalog(DATA / "catalog.json", DATA / "recipes")
        seafile = catalog.apps["seafile"]
        self.assertIn("Cài xong chiếm khoảng 185 MB", seafile.cons["vi"])
        self.assertIn("Takes about 185 MB once installed", seafile.cons["en"])
        self.assertIn("Nặng: tải về 1,7 GB, cài xong khoảng 2,7 GB", catalog.apps["ollama"].cons["vi"][0])
        self.assertIn("about 2.7 GB installed", catalog.apps["ollama"].cons["en"][0])
        self.assertIn("Cài xong chiếm khoảng 15 MB.", catalog.apps["onedrive"].warning.points["vi"])
        for app in catalog.apps.values():
            for value in (app.pros, app.cons):
                self.assertNotIn("{size}", json.dumps(value, ensure_ascii=False), app.id)
        self.assertEqual(("185 MB", "1,6 GB", "1.6 GB"), (size_words(185, True), size_words(1557, True),
                                                           size_words(1557, False)))

    def test_vi_and_en_say_the_size_alike(self) -> None:
        for app in RAW["apps"]:
            for key in ("pros", "cons"):
                value = app.get(key, {})
                self.assertEqual(sum("{size}" in t for t in value.get("vi", [])),
                                 sum("{size}" in t for t in value.get("en", [])), (app["id"], key))


if __name__ == "__main__":
    unittest.main()
