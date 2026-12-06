"""Sizes, counts and dates as text, in Vietnamese or English.

Both languages are built here from the `vi` flag (None means the user's language), without gettext.
"""

from __future__ import annotations

import unicodedata
from datetime import date, datetime

from .i18n import prefers_vietnamese

_MB = 1024**2
_GB = 1024**3
_WEEKDAYS_VI = ("Thứ Hai", "Thứ Ba", "Thứ Tư", "Thứ Năm", "Thứ Sáu", "Thứ Bảy", "Chủ Nhật")
_WEEKDAYS_EN = ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday")
_MONTHS_EN = ("January", "February", "March", "April", "May", "June", "July", "August", "September",
              "October", "November", "December")


def _is_vi(vi: bool | None) -> bool:
    return prefers_vietnamese() if vi is None else vi


def fold(text: str) -> str:
    """Lower case without Vietnamese accents, so a search typed without them still finds the app."""

    # chr(0x111) is the Vietnamese d with a stroke, which has no decomposed form.
    decomposed = unicodedata.normalize("NFD", text.casefold().replace(chr(0x111), "d"))
    return "".join(char for char in decomposed if not unicodedata.combining(char))


def _amount(n_bytes: int, vi: bool) -> str | None:
    """The number and unit, or None when it is under 1 MB. The unit is chosen after rounding, so 1023.6 MB is "1 GB"
    and 9.96 GB is "10 GB"; a whole number of gigabytes has no ",0" (as plan.format_size)."""

    if n_bytes < _MB:
        return None
    megabytes = round(n_bytes / _MB)
    if megabytes < 1024:
        return f"{megabytes} MB"
    gigabytes = round(n_bytes / _GB, 1)
    number = f"{round(gigabytes)}" if gigabytes >= 10 else f"{gigabytes:.1f}".removesuffix(".0")
    return f"{number.replace('.', ',') if vi else number} GB"


def size_text(n_bytes: int, *, vi: bool | None = None) -> str:
    vi = _is_vi(vi)
    amount = _amount(n_bytes, vi)
    if amount is None:
        return "dưới 1 MB" if vi else "under 1 MB"
    return f"khoảng {amount}" if vi else f"about {amount}"


def ram_text(n_bytes: int, *, vi: bool | None = None) -> str:
    return f"{size_text(n_bytes, vi=vi)} RAM"


def count_text(n: int, *, vi: bool | None = None) -> str:
    grouped = f"{n:,}"
    return grouped.replace(",", ".") if _is_vi(vi) else grouped


def day_text(day: date, today: date, *, vi: bool | None = None) -> str:
    vi = _is_vi(vi)
    age = (today - day).days
    if age == 0:
        return "Hôm nay" if vi else "Today"
    if age == 1:
        return "Hôm qua" if vi else "Yesterday"
    if vi:
        if day.year != today.year:
            return f"{day.day}/{day.month}/{day.year}"
        return f"{_WEEKDAYS_VI[day.weekday()]}, {day.day}/{day.month}"
    month = _MONTHS_EN[day.month - 1]
    if day.year != today.year:
        return f"{month} {day.day}, {day.year}"
    return f"{_WEEKDAYS_EN[day.weekday()]}, {month} {day.day}"


def clock_text(moment: datetime, now: datetime, *, vi: bool | None = None) -> str:
    vi = _is_vi(vi)
    time = f"{moment.hour}:{moment.minute:02d}"
    age = (now.date() - moment.date()).days
    if age == 0:
        return f"{time} hôm nay" if vi else f"{time} today"
    if age == 1:
        return f"{time} hôm qua" if vi else f"{time} yesterday"
    if vi:
        if moment.year != now.year:
            return f"{time} ngày {moment.day}/{moment.month}/{moment.year}"
        return f"{time} ngày {moment.day}/{moment.month}"
    month = _MONTHS_EN[moment.month - 1]
    if moment.year != now.year:
        return f"{time} on {month} {moment.day}, {moment.year}"
    return f"{time} on {month} {moment.day}"


def amount_text(n_bytes: int, *, vi: bool | None = None) -> str:
    """The size without the "about": `210 MB`, `1,3 GB`; under 1 MB gives `under 1 MB`."""

    vi = _is_vi(vi)
    amount = _amount(n_bytes, vi)
    if amount is not None:
        return amount
    return "dưới 1 MB" if vi else "under 1 MB"
