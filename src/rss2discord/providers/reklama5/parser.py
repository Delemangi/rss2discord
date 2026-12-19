from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from typing import Final
from urllib.parse import parse_qsl, urljoin, urlsplit

from bs4 import BeautifulSoup, Tag

from rss2discord.models import EntryId
from rss2discord.providers.reklama5.page_validation import (
    normalized_text,
    validate_reklama5_page,
)
from rss2discord.providers.reklama5.scope import REKLAMA5_LABEL, Reklama5PageRequest
from rss2discord.transports.base import FeedFetchError
from rss2discord.transports.listing_activity import (
    ACTIVITY_MONTHS,
    ACTIVITY_TIME_PATTERN,
    SKOPJE,
    TODAY_PATTERN,
    YESTERDAY_PATTERN,
    localize_wall_time,
)

_DATE_PATTERN: Final = re.compile(
    rf"(?P<day>\d{{2}})/(?P<month>\d{{2}})/(?P<year>\d{{4}}) {ACTIVITY_TIME_PATTERN}",
    re.ASCII,
)
_MONTH_PATTERN: Final = re.compile(
    rf"(?P<day>\d{{1,2}}) (?P<month>{'|'.join(ACTIVITY_MONTHS)}) {ACTIVITY_TIME_PATTERN}",
)
_IMAGE_PATTERN: Final = re.compile(
    r"background-image\s*+:\s*+url\(\s*+(['\"]?)(?P<url>[^)'\"]++)\1\s*+\)",
    re.IGNORECASE,
)
_SUMMARY_LENGTH: Final = 2_000
_NEW_AD_BADGE_SUFFIX: Final = " НОВ ОГЛАС"
_MAX_YEARLESS_DATE_LOOKBACK_YEARS: Final = 8
_PROMOTED_MARKERS: Final = frozenset({"промовирано", "promoted"})


@dataclass(frozen=True, slots=True)
class Reklama5Listing:
    entry_id: EntryId
    url: str
    title: str
    summary: str
    price: str
    location: str
    category: str
    activity_at: datetime
    image_url: str | None


@dataclass(frozen=True, slots=True)
class Reklama5Page:
    listings: tuple[Reklama5Listing, ...]
    organic_ids: frozenset[EntryId]
    organic_row_count: int
    promoted_row_count: int
    result_count: int
    terminal: bool


def parse_reklama5_page(
    html: bytes,
    request: Reklama5PageRequest,
    now: datetime,
) -> Reklama5Page:
    if now.tzinfo is None or now.utcoffset() is None:
        raise FeedFetchError(REKLAMA5_LABEL, "InvalidClock")
    local_now = now.astimezone(SKOPJE)
    soup = BeautifulSoup(html, "html.parser")
    evidence = validate_reklama5_page(soup, request)
    listings: list[Reklama5Listing] = []
    organic_ids: set[EntryId] = set()
    organic_row_count = 0
    promoted_row_count = 0
    for card in soup.select("#sr-holder > .ad-top-div"):
        if _is_promoted(card):
            promoted_row_count += 1
            continue

        identity = _listing_identity(card, request)
        if identity is None:
            continue
        organic_ids.add(identity[1])
        organic_row_count += 1
        listing = _parse_listing(card, request, local_now, identity)
        if listing is not None:
            listings.append(listing)
    frozen_ids = frozenset(organic_ids)
    has_paginator_links = bool(evidence.paginator_pages)
    if evidence.result_count == 0:
        if frozen_ids or has_paginator_links:
            raise FeedFetchError(REKLAMA5_LABEL, "InvalidPage")
        terminal = True
    else:
        terminal = bool(frozen_ids) and not any(
            page > request.page for page in evidence.paginator_pages
        )
    return Reklama5Page(
        listings=tuple(listings),
        organic_ids=frozen_ids,
        organic_row_count=organic_row_count,
        promoted_row_count=promoted_row_count,
        result_count=evidence.result_count,
        terminal=terminal,
    )


def _parse_listing(
    card: Tag,
    request: Reklama5PageRequest,
    local_now: datetime,
    identity: tuple[Tag, EntryId, str],
) -> Reklama5Listing | None:
    link, entry_id, canonical_url = identity
    title = normalized_text(link)
    activity_text = normalized_text(card.select_one(".ad-date-div-1"))
    activity_at = _parse_activity(
        activity_text.removesuffix(_NEW_AD_BADGE_SUFFIX),
        local_now,
    )
    if not title or activity_at is None:
        return None
    summary = normalized_text(card.select_one(".searchAdDesc"))
    if len(summary) > _SUMMARY_LENGTH:
        summary = f"{summary[: _SUMMARY_LENGTH - 3]}..."
    return Reklama5Listing(
        entry_id=entry_id,
        url=canonical_url,
        title=title,
        summary=summary,
        price=normalized_text(card.select_one(".search-ad-price")),
        location=normalized_text(card.select_one(".city-span")),
        category=normalized_text(card.select_one(".ad-category-div small")),
        activity_at=activity_at,
        image_url=_image_url(card, request),
    )


def _is_promoted(card: Tag) -> bool:
    promotion = card.select_one(".promotedBtn")
    if promotion is None:
        return False
    if normalized_text(promotion).casefold() not in _PROMOTED_MARKERS:
        raise FeedFetchError(REKLAMA5_LABEL, "InvalidPromotionMarker")
    return True


def _listing_identity(
    card: Tag,
    request: Reklama5PageRequest,
) -> tuple[Tag, EntryId, str] | None:
    link = card.select_one(".SearchAdTitle[href]")
    href = _attribute(link, "href")
    if link is None or href is None:
        return None
    origin = f"https://{request.scope.host}"
    try:
        parsed = urlsplit(urljoin(f"{origin}/", href))
        port = 443 if parsed.port is None else parsed.port
    except ValueError:
        return None
    ad_values = [
        value
        for key, value in parse_qsl(parsed.query, keep_blank_values=True)
        if key == "ad"
    ]
    if (
        parsed.scheme != "https"
        or parsed.hostname != request.scope.host
        or port != request.scope.port
        or parsed.username is not None
        or parsed.password is not None
        or parsed.path != "/AdDetails"
        or len(ad_values) != 1
        or not ad_values[0].isdecimal()
    ):
        return None
    entry_id = EntryId(ad_values[0])
    return link, entry_id, f"{origin}/AdDetails?ad={entry_id}"


def _parse_activity(value: str, local_now: datetime) -> datetime | None:
    try:
        if match := TODAY_PATTERN.fullmatch(value):
            wall_date = local_now.date()
        elif match := YESTERDAY_PATTERN.fullmatch(value):
            wall_date = local_now.date() - timedelta(days=1)
        elif match := _DATE_PATTERN.fullmatch(value):
            wall_date = date(
                int(match.group("year")),
                int(match.group("month")),
                int(match.group("day")),
            )
        elif match := _MONTH_PATTERN.fullmatch(value):
            return _yearless_activity(match, local_now)
        else:
            return None
        return localize_wall_time(wall_date, match)
    except ValueError:
        return None


def _yearless_activity(match: re.Match[str], local_now: datetime) -> datetime | None:
    month = ACTIVITY_MONTHS[match.group("month")]
    day = int(match.group("day"))
    oldest_year = local_now.year - _MAX_YEARLESS_DATE_LOOKBACK_YEARS
    for year in range(local_now.year, oldest_year - 1, -1):
        try:
            wall_date = date(year, month, day)
        except ValueError:
            continue
        candidate = localize_wall_time(wall_date, match)
        if candidate is not None and candidate.astimezone(UTC) <= local_now.astimezone(
            UTC,
        ):
            return candidate
    return None


def _image_url(card: Tag, request: Reklama5PageRequest) -> str | None:
    style = _attribute(card.select_one(".ad-image"), "style")
    if style is None or (match := _IMAGE_PATTERN.search(style)) is None:
        return None
    raw_url = match.group("url").strip()
    try:
        candidate = (
            urljoin(f"https://{request.scope.host}/", raw_url)
            if raw_url.startswith("//")
            else raw_url
        )
        parsed = urlsplit(candidate)
        host, _ = parsed.hostname, parsed.port
    except ValueError:
        return None
    if (
        parsed.scheme != "https"
        or host is None
        or parsed.username is not None
        or parsed.password is not None
    ):
        return None
    return candidate


def _attribute(node: Tag | None, name: str) -> str | None:
    if node is None:
        return None
    value = node.get(name)
    if not isinstance(value, str):
        return None
    return value.strip()
