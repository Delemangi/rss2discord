"""Fetch one bounded GitHub Trending page."""

from __future__ import annotations

import re
import time
from collections.abc import Callable
from typing import Final
from urllib.parse import parse_qsl, unquote, urlencode, urlsplit

from rss2discord.fetch_errors import FeedFetchError
from rss2discord.providers.github_trending.bounds import (
    GITHUB_HOST,
    GITHUB_TRENDING_LABEL,
    GITHUB_TRENDING_PERIODS,
    MAX_GITHUB_TRENDING_RESPONSE_BYTES,
    MAX_GITHUB_TRENDING_SCAN_SECONDS,
)
from rss2discord.providers.github_trending.models import TrendingRepository
from rss2discord.providers.github_trending.parser import parse_trending_page
from rss2discord.transports.paced_scan import PacedScan, PacedScanLimits

_PATH_RE: Final = re.compile(r"/trending(?:/([A-Za-z0-9%.+_-]{1,100}))?")
_LANGUAGE_RE: Final = re.compile(r"(?!developers$|\.+$)[^/\\]+", re.IGNORECASE)
_SPOKEN_LANGUAGE_RE: Final = re.compile(r"[a-z]{2}")
_MINIMUM_STARS_RE: Final = re.compile(r"[1-9]\d{0,5}", re.ASCII)

SCAN_LIMITS: Final = PacedScanLimits(
    label=GITHUB_TRENDING_LABEL,
    max_seconds=MAX_GITHUB_TRENDING_SCAN_SECONDS,
    max_bytes=MAX_GITHUB_TRENDING_RESPONSE_BYTES,
    max_response_bytes=MAX_GITHUB_TRENDING_RESPONSE_BYTES,
    accept="text/html",
)


class GitHubTrendingClient:
    def __init__(self, sleep: Callable[[float], None] = time.sleep) -> None:
        self._sleep = sleep

    def fetch_repositories(
        self,
        url: str,
        is_shutdown_requested: Callable[[], bool] = lambda: False,
    ) -> tuple[TrendingRepository, ...]:
        page_url, minimum_stars = parse_trending_url(url)
        scan = PacedScan(SCAN_LIMITS, is_shutdown_requested, self._sleep)
        return tuple(
            repository
            for repository in parse_trending_page(scan.fetch(page_url))
            # An unreadable count is kept, so a page change cannot hide everything.
            if repository.gained_stars is None
            or repository.gained_stars >= minimum_stars
        )


def parse_trending_url(url: str) -> tuple[str, int]:
    """Split a feed URL into GitHub's page URL and our own ?min_stars= filter.

    Only a Trending page with its own period and language filters is accepted.
    """
    try:
        parsed = urlsplit(url)
        pairs = (
            parse_qsl(parsed.query, keep_blank_values=True, strict_parsing=True)
            if parsed.query
            else []
        )
    except ValueError:
        raise FeedFetchError(GITHUB_TRENDING_LABEL, "InvalidUrl") from None
    query = dict(pairs)
    path = _PATH_RE.fullmatch(parsed.path)
    if (
        parsed.scheme != "https"
        or parsed.netloc != GITHUB_HOST
        or parsed.fragment
        or path is None
        or _LANGUAGE_RE.fullmatch(unquote(path[1] or "any")) is None
        or len(query) != len(pairs)
        or not query.keys() <= {"since", "spoken_language_code", "min_stars"}
        or query.get("since", "daily") not in GITHUB_TRENDING_PERIODS
        or not _SPOKEN_LANGUAGE_RE.fullmatch(query.get("spoken_language_code", "en"))
        or not _MINIMUM_STARS_RE.fullmatch(query.get("min_stars", "1"))
    ):
        raise FeedFetchError(GITHUB_TRENDING_LABEL, "InvalidUrl")
    minimum_stars = int(query.pop("min_stars", "0"))
    return parsed._replace(query=urlencode(query)).geturl(), minimum_stars
