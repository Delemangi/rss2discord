"""Fetch popular Show HN posts from Hacker News' Algolia search API."""

from __future__ import annotations

import re
import time
from collections.abc import Callable
from typing import Final
from urllib.parse import parse_qsl, urlencode, urlsplit

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, ValidationError

from rss2discord.fetch_errors import FeedFetchError
from rss2discord.providers.tolerant_items import TolerantItems, valid_items
from rss2discord.transports.paced_scan import PacedScan, PacedScanLimits

SHOW_HN_LABEL: Final = "Show HN"
SHOW_HN_SEARCH_URL: Final = "https://hn.algolia.com/api/v1/search_by_date"
DEFAULT_MINIMUM_POINTS: Final = "100"
# Matches how many stories the Hacker News adapter enriches in one scan.
MAX_SHOW_HN_POSTS: Final = 30
MAX_SHOW_HN_RESPONSE_BYTES: Final = 4 * 1024 * 1024
_POINTS: Final = re.compile(r"[1-9][0-9]{0,4}", re.ASCII)

SCAN_LIMITS: Final = PacedScanLimits(
    label=SHOW_HN_LABEL,
    max_seconds=60.0,
    max_bytes=MAX_SHOW_HN_RESPONSE_BYTES,
    max_response_bytes=MAX_SHOW_HN_RESPONSE_BYTES,
    accept="application/json",
)


class ShowHnPost(BaseModel):
    model_config = ConfigDict(extra="ignore", frozen=True)

    id: str = Field(alias="objectID", pattern=r"^[0-9]{1,20}$")
    title: str = Field(min_length=1, max_length=1000)
    # Text posts have no outside link.
    url: str | None = None
    author: str = ""
    created_at: AwareDatetime

    @property
    def discussion_url(self) -> str:
        return f"https://news.ycombinator.com/item?id={self.id}"


class ShowHnSearchPage(BaseModel):
    model_config = ConfigDict(extra="ignore", frozen=True)

    hits: TolerantItems[ShowHnPost]


def search_url(feed_url: str) -> str:
    """Turn a Show HN page URL and its optional ?points= into a search URL."""
    try:
        parts = urlsplit(feed_url)
        query = parse_qsl(parts.query, keep_blank_values=True)
    except ValueError:
        raise FeedFetchError(SHOW_HN_LABEL, "InvalidUrl") from None
    points = dict(query).get("points", DEFAULT_MINIMUM_POINTS)
    if (
        (parts.scheme, parts.netloc, parts.path)
        != ("https", "news.ycombinator.com", "/show")
        or parts.fragment
        or [key for key, _ in query] not in ([], ["points"])
        or _POINTS.fullmatch(points) is None
    ):
        raise FeedFetchError(SHOW_HN_LABEL, "InvalidUrl")
    parameters = {
        "tags": "show_hn",
        "numericFilters": f"points>={points}",
        "hitsPerPage": MAX_SHOW_HN_POSTS,
    }
    return f"{SHOW_HN_SEARCH_URL}?{urlencode(parameters)}"


def fetch_show_hn_posts(
    feed_url: str,
    is_shutdown_requested: Callable[[], bool] = lambda: False,
) -> tuple[ShowHnPost, ...]:
    """Return the newest posts at or above the feed's points, newest first."""
    url = search_url(feed_url)
    content = PacedScan(SCAN_LIMITS, is_shutdown_requested, time.sleep).fetch(url)
    try:
        page = ShowHnSearchPage.model_validate_json(content)
    except ValidationError:
        raise FeedFetchError(SHOW_HN_LABEL, "InvalidResponse") from None
    return valid_items(page.hits)
