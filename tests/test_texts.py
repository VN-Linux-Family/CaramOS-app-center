"""Text helpers: sizes, counts and days in Vietnamese and English."""

from __future__ import annotations

import unittest
from datetime import date, datetime

from caramos_app_center import texts


class TextsTests(unittest.TestCase):
    def test_fold(self) -> None:
        self.assertEqual("trinh duyet duc", texts.fold("Trình duyệt Đức"))

    def test_sizes(self) -> None:
        MB, GB = 1024**2, 1024**3
        self.assertEqual("khoảng 210 MB", texts.size_text(210 * MB, vi=True))
        self.assertEqual("khoảng 1,3 GB", texts.size_text(int(1.3 * GB), vi=True))
        self.assertEqual("khoảng 12 GB", texts.size_text(12 * GB, vi=True))
        self.assertEqual("dưới 1 MB", texts.size_text(300 * 1024, vi=True))
        self.assertEqual("about 1.3 GB", texts.size_text(int(1.3 * GB), vi=False))

    def test_ram_and_counts(self) -> None:
        self.assertEqual("khoảng 420 MB RAM", texts.ram_text(420 * 1024**2, vi=True))
        self.assertEqual("1.009", texts.count_text(1009, vi=True))
        self.assertEqual("1,009", texts.count_text(1009, vi=False))

    def test_days(self) -> None:
        today = date(2026, 12, 5)
        self.assertEqual("Hôm nay", texts.day_text(today, today, vi=True))
        self.assertEqual("Hôm qua", texts.day_text(date(2026, 12, 4), today, vi=True))
        self.assertEqual("Thứ Năm, 3/12", texts.day_text(date(2026, 12, 3), today, vi=True))
        self.assertEqual("3/12/2025", texts.day_text(date(2025, 12, 3), today, vi=True))
        self.assertEqual("Thursday, December 3", texts.day_text(date(2026, 12, 3), today, vi=False))

    def test_clock(self) -> None:
        now = datetime(2026, 12, 5, 15, 0)
        self.assertEqual("9:12 hôm nay", texts.clock_text(datetime(2026, 12, 5, 9, 12), now, vi=True))
        self.assertEqual("9:12 hôm qua", texts.clock_text(datetime(2026, 12, 4, 9, 12), now, vi=True))
        self.assertEqual("9:12 ngày 3/12", texts.clock_text(datetime(2026, 12, 3, 9, 12), now, vi=True))
        self.assertEqual("9:12 today", texts.clock_text(datetime(2026, 12, 5, 9, 12), now, vi=False))

    def test_amount_has_no_about(self) -> None:
        self.assertEqual("210 MB", texts.amount_text(210 * 1024**2, vi=True))
        self.assertEqual("1,3 GB", texts.amount_text(int(1.3 * 1024**3), vi=True))
        self.assertEqual("1.3 GB", texts.amount_text(int(1.3 * 1024**3), vi=False))
        self.assertEqual("dưới 1 MB", texts.amount_text(10, vi=True))

    def test_the_unit_is_chosen_after_rounding(self) -> None:
        # Final review F14: 1023.6 MB rounds to 1024 MB, which is 1 GB; 9.96 GB rounds to 10.0, which has no decimal.
        MB, GB = 1024**2, 1024**3
        self.assertEqual("about 1 GB", texts.size_text(int(1023.6 * MB), vi=False))
        self.assertEqual("khoảng 1 GB", texts.size_text(int(1023.6 * MB), vi=True))
        self.assertEqual("about 1023 MB", texts.size_text(int(1023.4 * MB), vi=False))
        self.assertEqual("about 1 GB", texts.size_text(GB, vi=False))
        self.assertEqual("about 10 GB", texts.size_text(int(9.96 * GB), vi=False))
        self.assertEqual("khoảng 10 GB", texts.size_text(int(9.96 * GB), vi=True))
        self.assertEqual("about 9.9 GB", texts.size_text(int(9.94 * GB), vi=False))
        self.assertEqual("khoảng 9,9 GB", texts.size_text(int(9.94 * GB), vi=True))
        self.assertEqual("2 GB", texts.amount_text(int(2.04 * GB), vi=False))


if __name__ == "__main__":
    unittest.main()
