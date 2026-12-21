"""Fetch every active job matching one Kariera.mk API query."""

from __future__ import annotations

import json
import logging
import time
from collections.abc import Callable
from typing import Final
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from pydantic import ValidationError

from rss2discord.fetch_errors import FeedFetchError
from rss2discord.providers.kariera_mk.bounds import (
    KARIERA_MK_HOST,
    KARIERA_MK_LABEL,
    KARIERA_MK_PAGE_DELAY_SECONDS,
    KARIERA_MK_PAGE_SIZE,
    KARIERA_MK_PATHS,
    MAX_KARIERA_MK_PAGES,
    MAX_KARIERA_MK_RESPONSE_BYTES,
    MAX_KARIERA_MK_SCAN_BYTES,
    MAX_KARIERA_MK_SCAN_SECONDS,
)
from rss2discord.providers.kariera_mk.models import KarieraJob, KarieraPage
from rss2discord.transports.paced_scan import PacedScan, PacedScanLimits

logger = logging.getLogger(__name__)

SCAN_LIMITS: Final = PacedScanLimits(
    label=KARIERA_MK_LABEL,
    max_seconds=MAX_KARIERA_MK_SCAN_SECONDS,
    max_bytes=MAX_KARIERA_MK_SCAN_BYTES,
    max_response_bytes=MAX_KARIERA_MK_RESPONSE_BYTES,
    accept="application/json",
)
_PAGING_PARAMETERS: Final = frozenset({"page", "limit"})


def query_url(url: str) -> tuple[str, list[tuple[str, str]]]:
    """Return the API endpoint and filters, defaulting to active jobs only."""
    try:
        parts = urlsplit(url)
        query = parse_qsl(parts.query, keep_blank_values=True)
    except ValueError:
        raise FeedFetchError(KARIERA_MK_LABEL, "InvalidUrl") from None
    if (
        parts.scheme != "https"
        or parts.hostname != KARIERA_MK_HOST
        or parts.port is not None
        or parts.username is not None
        or parts.path not in KARIERA_MK_PATHS
        or parts.fragment
    ):
        raise FeedFetchError(KARIERA_MK_LABEL, "InvalidUrl")
    filters = [(key, value) for key, value in query if key not in _PAGING_PARAMETERS]
    if not any(key == "status" for key, _ in filters):
        filters.append(("status", "active"))
    endpoint = urlunsplit(("https", KARIERA_MK_HOST, parts.path, "", ""))
    return endpoint, filters


class KarieraMkClient:
    def __init__(self, sleep: Callable[[float], None] = time.sleep) -> None:
        self._sleep = sleep

    def fetch_jobs(
        self,
        url: str,
        is_shutdown_requested: Callable[[], bool] = lambda: False,
    ) -> list[KarieraJob]:
        endpoint, filters = query_url(url)
        scan = PacedScan(SCAN_LIMITS, is_shutdown_requested, self._sleep)
        jobs: dict[str, KarieraJob] = {}
        for page_number in range(1, MAX_KARIERA_MK_PAGES + 1):
            if page_number > 1:
                scan.pause(KARIERA_MK_PAGE_DELAY_SECONDS)
            query = urlencode(
                [*filters, ("page", page_number), ("limit", KARIERA_MK_PAGE_SIZE)],
            )
            page = parse_page(scan.fetch(f"{endpoint}?{query}"))
            for job in parse_jobs(page):
                jobs.setdefault(job.id, job)
            if not page.has_more:
                return list(jobs.values())
        logger.warning(
            "Kariera.mk query has more than %d pages; newest jobs only",
            MAX_KARIERA_MK_PAGES,
        )
        return list(jobs.values())


def parse_page(content: bytes) -> KarieraPage:
    try:
        return KarieraPage.model_validate(json.loads(content))
    except ValueError, ValidationError:
        raise FeedFetchError(KARIERA_MK_LABEL, "InvalidResponse") from None


def parse_jobs(page: KarieraPage) -> list[KarieraJob]:
    """Validate a page's jobs, skipping (and logging) malformed ones."""
    jobs: list[KarieraJob] = []
    skipped = 0
    for raw in page.items:
        try:
            jobs.append(KarieraJob.model_validate(raw))
        except ValidationError:
            skipped += 1
    if skipped:
        logger.warning("Skipped %d malformed Kariera.mk jobs", skipped)
    return jobs
