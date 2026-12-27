"""Fetch a repository's published security advisories from GitHub's API."""

from __future__ import annotations

import re
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Final
from urllib.parse import parse_qsl, urlencode, urlsplit

from pydantic import TypeAdapter, ValidationError

from rss2discord.fetch_errors import FeedFetchError
from rss2discord.providers.github_advisories.bounds import (
    ADVISORIES_PER_PAGE,
    DEFAULT_MINIMUM_SEVERITY,
    GITHUB_ADVISORIES_LABEL,
    MAX_ADVISORIES_RESPONSE_BYTES,
    MAX_ADVISORIES_SCAN_SECONDS,
    SEVERITY_PARAMETER,
    SEVERITY_RANKS,
)
from rss2discord.providers.github_advisories.models import Advisory
from rss2discord.providers.tolerant_items import TolerantItems, valid_items
from rss2discord.transports.paced_scan import PacedScan, PacedScanLimits

SCAN_LIMITS: Final = PacedScanLimits(
    label=GITHUB_ADVISORIES_LABEL,
    max_seconds=MAX_ADVISORIES_SCAN_SECONDS,
    max_bytes=MAX_ADVISORIES_RESPONSE_BYTES,
    max_response_bytes=MAX_ADVISORIES_RESPONSE_BYTES,
    accept="application/vnd.github+json",
)
_PATH_RE: Final = re.compile(
    r"/repos/([A-Za-z0-9-]{1,39}/[A-Za-z0-9._-]{1,100})/security-advisories",
)
_ADVISORIES: Final[TypeAdapter[tuple[Advisory | None, ...]]] = TypeAdapter(
    TolerantItems[Advisory],
)


@dataclass(frozen=True, slots=True)
class AdvisorySource:
    repository: str
    minimum_severity: str

    @classmethod
    def from_url(cls, url: str) -> AdvisorySource:
        """Read a repository's API URL and its optional ?min_severity= filter."""
        try:
            parts = urlsplit(url)
            query = parse_qsl(
                parts.query,
                keep_blank_values=True,
                strict_parsing=bool(parts.query),
            )
        except ValueError:
            raise FeedFetchError(GITHUB_ADVISORIES_LABEL, "InvalidUrl") from None
        path = _PATH_RE.fullmatch(parts.path)
        severity = dict(query).get(SEVERITY_PARAMETER, DEFAULT_MINIMUM_SEVERITY)
        if (
            (parts.scheme, parts.netloc) != ("https", "api.github.com")
            or path is None
            or parts.fragment
            or [key for key, _ in query] not in ([], [SEVERITY_PARAMETER])
            or severity not in SEVERITY_RANKS
        ):
            raise FeedFetchError(GITHUB_ADVISORIES_LABEL, "InvalidUrl")
        return cls(path[1], severity)

    @property
    def api_url(self) -> str:
        parameters = {
            "state": "published",
            "sort": "published",
            "direction": "desc",
            "per_page": ADVISORIES_PER_PAGE,
        }
        return (
            f"https://api.github.com/repos/{self.repository}/security-advisories"
            f"?{urlencode(parameters)}"
        )


def fetch_advisories(
    source: AdvisorySource,
    is_shutdown_requested: Callable[[], bool] = lambda: False,
) -> tuple[Advisory, ...]:
    """Return current advisories at or above the source's severity, newest first."""
    scan = PacedScan(SCAN_LIMITS, is_shutdown_requested, time.sleep)
    try:
        advisories = _ADVISORIES.validate_json(scan.fetch(source.api_url))
    except ValidationError:
        raise FeedFetchError(GITHUB_ADVISORIES_LABEL, "InvalidResponse") from None
    minimum_rank = SEVERITY_RANKS[source.minimum_severity]
    return tuple(
        advisory
        for advisory in valid_items(advisories)
        if advisory.withdrawn_at is None and advisory.severity_rank >= minimum_rank
    )
