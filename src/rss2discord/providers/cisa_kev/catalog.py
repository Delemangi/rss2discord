"""Fetch and validate CISA's Known Exploited Vulnerabilities catalog."""

from __future__ import annotations

import json
import logging
import time
from collections.abc import Callable
from typing import Final

from pydantic import ValidationError

from rss2discord.fetch_errors import FeedFetchError
from rss2discord.providers.cisa_kev.bounds import (
    CISA_KEV_LABEL,
    CISA_KEV_URL,
    MAX_CISA_KEV_ENTRIES,
    MAX_CISA_KEV_RESPONSE_BYTES,
    MAX_CISA_KEV_SCAN_SECONDS,
)
from rss2discord.providers.cisa_kev.models import KevCatalog, KevEntry
from rss2discord.transports.paced_scan import PacedScan, PacedScanLimits

logger = logging.getLogger(__name__)

SCAN_LIMITS: Final = PacedScanLimits(
    label=CISA_KEV_LABEL,
    max_seconds=MAX_CISA_KEV_SCAN_SECONDS,
    max_bytes=MAX_CISA_KEV_RESPONSE_BYTES,
    max_response_bytes=MAX_CISA_KEV_RESPONSE_BYTES,
    accept="application/json",
    response_seconds=60.0,
)


class CisaKevClient:
    def __init__(self, sleep: Callable[[float], None] = time.sleep) -> None:
        self._sleep = sleep

    def fetch_catalog(
        self,
        url: str,
        is_shutdown_requested: Callable[[], bool] = lambda: False,
    ) -> KevCatalog:
        if url != CISA_KEV_URL:
            raise FeedFetchError(CISA_KEV_LABEL, "InvalidUrl")
        content = PacedScan(SCAN_LIMITS, is_shutdown_requested, self._sleep).fetch(url)
        return parse_catalog(content)


def parse_catalog(content: bytes) -> KevCatalog:
    """Validate the catalog, skipping (and logging) malformed entries."""
    try:
        payload = json.loads(content)
        released_at = payload["dateReleased"]
        raw_entries = payload["vulnerabilities"]
    except KeyError, TypeError, ValueError:
        raise FeedFetchError(CISA_KEV_LABEL, "InvalidResponse") from None
    if not isinstance(raw_entries, list) or len(raw_entries) > MAX_CISA_KEV_ENTRIES:
        raise FeedFetchError(CISA_KEV_LABEL, "InvalidResponse")
    entries: list[KevEntry] = []
    skipped = 0
    for raw in raw_entries:
        try:
            entries.append(KevEntry.model_validate(raw))
        except ValidationError:
            skipped += 1
    if skipped:
        logger.warning("Skipped %d malformed CISA KEV entries", skipped)
    if not entries:
        raise FeedFetchError(CISA_KEV_LABEL, "EmptyCatalog")
    try:
        return KevCatalog(dateReleased=released_at, entries=tuple(entries))
    except ValidationError:
        raise FeedFetchError(CISA_KEV_LABEL, "InvalidResponse") from None
