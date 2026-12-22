"""Fetch recent incidents from any Statuspage-hosted status page."""

from __future__ import annotations

import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Final
from urllib.parse import parse_qsl, urlsplit

from pydantic import ValidationError

from rss2discord.fetch_errors import FeedFetchError
from rss2discord.providers.statuspage.bounds import (
    DEFAULT_MINIMUM_IMPACT,
    IMPACT_PARAMETER,
    IMPACT_RANKS,
    MAX_STATUSPAGE_RESPONSE_BYTES,
    MAX_STATUSPAGE_SCAN_SECONDS,
    STATUSPAGE_INCIDENTS_PATH,
    STATUSPAGE_LABEL,
)
from rss2discord.providers.statuspage.models import Incident, IncidentHistory
from rss2discord.providers.tolerant_items import valid_items
from rss2discord.transports.paced_scan import PacedScan, PacedScanLimits

SCAN_LIMITS: Final = PacedScanLimits(
    label=STATUSPAGE_LABEL,
    max_seconds=MAX_STATUSPAGE_SCAN_SECONDS,
    max_bytes=MAX_STATUSPAGE_RESPONSE_BYTES,
    max_response_bytes=MAX_STATUSPAGE_RESPONSE_BYTES,
    accept="application/json",
)


@dataclass(frozen=True, slots=True)
class StatusPage:
    origin: str
    minimum_impact: str

    @classmethod
    def from_url(cls, url: str) -> StatusPage:
        """Read a status page's home URL and its optional ?impact= filter."""
        try:
            parts = urlsplit(url)
            port = parts.port
            query = parse_qsl(
                parts.query,
                keep_blank_values=True,
                strict_parsing=bool(parts.query),
            )
        except ValueError:
            raise FeedFetchError(STATUSPAGE_LABEL, "InvalidUrl") from None
        minimum_impact = dict(query).get(IMPACT_PARAMETER, DEFAULT_MINIMUM_IMPACT)
        if (
            parts.scheme != "https"
            or not parts.hostname
            or port is not None
            or parts.username is not None
            or parts.path not in {"", "/"}
            or parts.fragment
            or [key for key, _ in query] not in ([], [IMPACT_PARAMETER])
            or minimum_impact not in IMPACT_RANKS
        ):
            raise FeedFetchError(STATUSPAGE_LABEL, "InvalidUrl")
        return cls(f"https://{parts.hostname}", minimum_impact)


class StatuspageClient:
    def __init__(self, sleep: Callable[[float], None] = time.sleep) -> None:
        self._sleep = sleep

    def fetch_incidents(
        self,
        page: StatusPage,
        is_shutdown_requested: Callable[[], bool] = lambda: False,
    ) -> tuple[Incident, ...]:
        """Return recent incidents at or above the page's minimum impact."""
        scan = PacedScan(SCAN_LIMITS, is_shutdown_requested, self._sleep)
        content = scan.fetch(f"{page.origin}{STATUSPAGE_INCIDENTS_PATH}")
        try:
            history = IncidentHistory.model_validate_json(content)
        except ValidationError:
            raise FeedFetchError(STATUSPAGE_LABEL, "InvalidResponse") from None
        minimum_rank = IMPACT_RANKS[page.minimum_impact]
        return tuple(
            incident
            for incident in valid_items(history.incidents)
            if incident.impact_rank >= minimum_rank
        )
