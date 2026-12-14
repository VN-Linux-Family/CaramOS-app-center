"""Reviews of an app (owner 2026-12-14: "chỗ review mình cũng làm được mà do đã có sẵn API rồi"): the stars and the
reviews people wrote on the VNLF apps site (apps.vietnamlinuxfamily.net), on the app's page in the App Center.

Reading needs no account: GET /api/apps/<id or slug>/reviews gives a page of reviews (newest or most helpful first) with
their replies, and the app's average and count. Signed in with the VNLF account (account.py), the same answer says which
review is the person's own (`mine`, wherever it is in the list) and which ones they found helpful. Writing, changing and
deleting the own review, replying and "Helpful" need the account; the site allows one review per account and app (a
second one answers 409, so changing it is PUT /api/reviews/<id>). The App Center offers to write a review only for an app
installed on the computer (the site has no such rule). Reporting a review goes to the CaramOS team as a report about
the app (app_reports.py, kind "other"), which the site's moderators read: the site has no report of its own for reviews.

An app of the App Center's catalog finds its page on the site by the same rule the site's apps find the catalog's
(Catalog.app_for_site), turned round (site_slug). Most of the catalog's own recipes (vendor .deb, AppImage, CLI tools)
are not on the site: their pages have no reviews.

The site's text is typed by people, so it is plain text here: control characters out, at most the site's limits.
Without GTK, so the tests can use it.
"""

from __future__ import annotations

import datetime
import math
import re
import urllib.parse
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass

from . import account
from .account import AccountError

PAGE_SIZE = 10
SORTS = ("newest", "helpful")
RATINGS = range(1, 6)
REVIEW_MAX = 2000      # the site's limits (routes/reviews.ts)
TITLE_MAX = 100
REPLY_MAX = 1000
NAME_MAX = 80
REVIEW_ID_RE = re.compile(r"^[0-9a-f]{32}$")
# The site's app ids and slugs: its own ids, Flathub ids (org.gimp.GIMP), names (chitup-office).
APP_KEY_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._+-]{0,199}$")
_CONTROL = re.compile(r"[\x00-\x08\x0b-\x1f\x7f]")
# Why a review is reported (the person picks one), as the note to the team says it.
REPORT_REASONS = ("spam", "abuse", "misleading", "other")


@dataclass(frozen=True)
class Reply:
    id: str
    author: str
    text: str
    created: str        # "YYYY-MM-DD HH:MM:SS", UTC, as the site writes it
    mine: bool = False


@dataclass(frozen=True)
class Review:
    id: str
    rating: int
    title: str
    text: str
    author: str
    created: str
    helpful_count: int = 0
    mine: bool = False
    helpful: bool = False   # the person found it helpful
    replies: tuple[Reply, ...] = ()


@dataclass(frozen=True)
class ReviewPage:
    app_id: str             # the site's id of the app: writing a review names it
    slug: str
    average: float | None   # None: no reviews yet
    count: int
    reviews: tuple[Review, ...]
    mine: Review | None     # the person's own review, wherever it is in the list
    sort: str
    page: int
    total_pages: int
    total: int

    @property
    def more(self) -> bool:
        return self.page < self.total_pages


# --- Text -----------------------------------------------------------------------------------------------------------

def clean_text(value: object, most: int) -> str:
    """Text people typed: lines kept (at most one empty line in a row), control characters and spaces at the ends of
    lines out, at most `most` characters."""

    if not isinstance(value, str):
        return ""
    text = _CONTROL.sub("", value.replace("\r\n", "\n").replace("\r", "\n").replace("\t", " "))
    lines = [line.strip() for line in text.split("\n")]
    text = re.sub(r"\n{3,}", "\n\n", "\n".join(lines)).strip()
    return text[:most].rstrip()


def _name(value: object) -> str:
    return " ".join(clean_text(value, NAME_MAX * 2).split())[:NAME_MAX]


def text_problem(text: str, most: int) -> str:
    """"" when text can be sent; "empty" or "long" otherwise (the site would refuse it)."""

    cleaned = clean_text(text, most + 1)
    if not cleaned:
        return "empty"
    if len(cleaned) > most:
        return "long"
    return ""


def stars(rating: float | None) -> tuple[int, int, int]:
    """(full, half, empty) stars out of 5 for a rating, to the nearest half."""

    if rating is None or not math.isfinite(rating):
        return 0, 0, 5
    halves = max(0, min(10, round(rating * 2)))
    full, half = divmod(halves, 2)
    return full, half, 5 - full - half


def day(created: str, lang: str = "vi", tz: datetime.tzinfo | None = None) -> str:
    """The day the site's time ("2026-12-14 03:20:00", UTC) falls on here: 14/12/2026; in English 14 Dec 2026."""

    try:
        when = datetime.datetime.strptime(created[:19], "%Y-%m-%d %H:%M:%S").replace(tzinfo=datetime.timezone.utc)
    except (TypeError, ValueError):
        return ""
    local = when.astimezone(tz)
    if lang == "en":
        month = ("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")[local.month - 1]
        return f"{local.day} {month} {local.year}"
    return local.strftime("%d/%m/%Y")


# --- The answer -----------------------------------------------------------------------------------------------------

def _int(value: object, low: int = 0) -> int:
    return value if isinstance(value, int) and not isinstance(value, bool) and value >= low else low


def _reply(raw: object) -> Reply | None:
    if not isinstance(raw, Mapping) or not isinstance(raw.get("id"), str):
        return None
    text = clean_text(raw.get("content"), REPLY_MAX)
    if not text:
        return None
    return Reply(id=raw["id"][:64], author=_name(raw.get("user_display_name")), text=text,
                 created=clean_text(raw.get("created_at"), 32), mine=raw.get("mine") is True)


def _review(raw: object) -> Review | None:
    if not isinstance(raw, Mapping) or not isinstance(raw.get("id"), str) or not REVIEW_ID_RE.fullmatch(raw["id"]):
        return None
    rating = raw.get("rating")
    text = clean_text(raw.get("content"), REVIEW_MAX)
    if not isinstance(rating, int) or isinstance(rating, bool) or rating not in RATINGS or not text:
        return None
    replies = raw.get("replies")
    return Review(id=raw["id"], rating=rating, title=" ".join(clean_text(raw.get("title"), TITLE_MAX).split()),
                  text=text, author=_name(raw.get("user_display_name")), created=clean_text(raw.get("created_at"), 32),
                  helpful_count=_int(raw.get("helpful_count")), mine=raw.get("mine") is True,
                  helpful=raw.get("helpful") is True,
                  replies=tuple(r for r in map(_reply, replies if isinstance(replies, list) else []) if r is not None))


def parse_page(raw: object) -> ReviewPage:
    """The site's answer to GET /api/apps/<key>/reviews. A review that is not what the site writes is left out; an
    answer that is not a page raises AccountError("refused")."""

    if not isinstance(raw, Mapping) or not isinstance(raw.get("app"), Mapping) or not isinstance(raw.get("reviews"), list):
        raise AccountError("refused", "not a page of reviews")
    app = raw["app"]
    app_id, slug = app.get("id"), app.get("slug")
    if not isinstance(app_id, str) or not APP_KEY_RE.fullmatch(app_id):
        raise AccountError("refused", "no app id")
    count = _int(app.get("review_count"))
    average = app.get("avg_rating")
    has_average = isinstance(average, (int, float)) and not isinstance(average, bool) and count > 0 and \
        1 <= average <= 5
    sort = raw.get("sort") if raw.get("sort") in SORTS else "newest"
    return ReviewPage(app_id=app_id, slug=slug if isinstance(slug, str) and APP_KEY_RE.fullmatch(slug) else app_id,
                      average=float(average) if has_average else None, count=count,
                      reviews=tuple(r for r in map(_review, raw["reviews"]) if r is not None),
                      mine=_review(raw.get("mine")), sort=sort, page=max(1, _int(raw.get("page"), 1)),
                      total_pages=_int(raw.get("total_pages")), total=_int(raw.get("total")))


# --- The site -------------------------------------------------------------------------------------------------------

Http = Callable[..., object]


def _url(path: str) -> str:
    return account._url(path)


def _key(value: str) -> str:
    if not APP_KEY_RE.fullmatch(value or ""):
        raise AccountError("not-found", "bad app id")
    return urllib.parse.quote(value, safe="")


def _review_id(value: str) -> str:
    if not REVIEW_ID_RE.fullmatch(value or ""):
        raise AccountError("not-found", "bad review id")
    return value


def page(key: str, *, sort: str = "newest", number: int = 1, token: str = "", http: Http = account._http,
         size: int = PAGE_SIZE) -> ReviewPage:
    """A page of an app's reviews (key: the site's id or slug of the app). token: signed in, the page says which
    review is the person's and which they found helpful. An app the site does not have: AccountError("not-found")."""

    query = urllib.parse.urlencode({"sort": sort if sort in SORTS else "newest", "page": max(1, number),
                                    "limit": size})
    return parse_page(http("GET", _url(f"/apps/{_key(key)}/reviews?{query}"), None, token))


def _conflict(error: AccountError) -> bool:
    return str(error).startswith("HTTP 409")


def write(token: str, app_id: str, rating: int, text: str, *, http: Http = account._http) -> str:
    """The person's review of the app; its id. Already reviewed (on the site, or on another computer):
    AccountError("exists")."""

    body = _review_body(rating, text)
    try:
        answer = http("POST", _url(f"/apps/{_key(app_id)}/reviews"), body, token)
    except AccountError as error:
        if _conflict(error):
            raise AccountError("exists", str(error)) from error
        raise
    review_id = answer.get("id") if isinstance(answer, Mapping) else None
    if not isinstance(review_id, str) or not REVIEW_ID_RE.fullmatch(review_id):
        raise AccountError("refused", "unexpected answer")
    return review_id


def edit(token: str, review_id: str, rating: int, text: str, *, http: Http = account._http) -> None:
    http("PUT", _url(f"/reviews/{_review_id(review_id)}"), _review_body(rating, text), token)


def _review_body(rating: int, text: str) -> dict:
    if rating not in RATINGS or text_problem(text, REVIEW_MAX):
        raise AccountError("refused", "not a review the site takes")
    return {"rating": int(rating), "content": clean_text(text, REVIEW_MAX)}


def delete(token: str, review_id: str, *, http: Http = account._http) -> None:
    http("DELETE", _url(f"/reviews/{_review_id(review_id)}"), None, token)


def reply(token: str, review_id: str, text: str, *, http: Http = account._http) -> None:
    if text_problem(text, REPLY_MAX):
        raise AccountError("refused", "not a reply the site takes")
    http("POST", _url(f"/reviews/{_review_id(review_id)}/reply"), {"content": clean_text(text, REPLY_MAX)}, token)


def helpful(token: str, review_id: str, *, http: Http = account._http) -> bool:
    """Press or take back "Helpful"; whether it is pressed now."""

    answer = http("POST", _url(f"/reviews/{_review_id(review_id)}/helpful"), None, token)
    return isinstance(answer, Mapping) and answer.get("helpful") is True


# --- Which page of the site ----------------------------------------------------------------------------------------

def site_slug(app, catalog, site_apps: Iterable) -> str:
    """The slug of the site's page for a catalog app (catalog.App), "" when the site has none. A site app the catalog
    takes for this app (Catalog.app_for_site: by Flathub id, by the site's app_center_id, by a slug that is a catalog
    id) wins; else a site app whose slug or Flathub id is the app's id, Flathub id or Flathub alias, whatever the case
    (the site's Thunderbird is org.mozilla.Thunderbird with the Flathub id org.mozilla.thunderbird)."""

    listed = list(site_apps)
    for site in listed:
        found = catalog.app_for_site(site.flatpak_id, site.slug, site.app_center_id)
        if found is not None and found.id == app.id:
            return site.slug
    keys = {key.casefold() for key in (app.id, app.flatpak_id, getattr(app, "flathub_alias", "")) if key}
    for site in listed:
        if site.slug.casefold() in keys or (site.flatpak_id and site.flatpak_id.casefold() in keys):
            return site.slug
    return ""


def report_note(review: Review, reason: str, note: str, *, words: Mapping[str, str]) -> str:
    """The note of a report about a review (app_reports kind "other"): which review, whose, its stars and its first
    words, why (words: the reasons as the person read them), and what the person added."""

    excerpt = " ".join(review.text.split())
    if len(excerpt) > 160:
        excerpt = excerpt[:159].rstrip() + "…"
    head = (f"Báo cáo đánh giá {review.id} của {review.author or '?'} ({review.rating}/5): \"{excerpt}\". "
            f"Lý do: {words.get(reason, reason)}.")
    extra = " ".join(note.split())
    return f"{head} {extra}".strip()
