"""Fetch every job matching one Vrabotuvanje.com.mk search."""

from __future__ import annotations

import json
import logging
import time
from collections.abc import Callable
from typing import Final
from urllib.parse import parse_qsl, urlencode, urlsplit

from pydantic import ValidationError

from rss2discord.fetch_errors import FeedFetchError
from rss2discord.providers.vrabotuvanje.bounds import (
    MAX_VRABOTUVANJE_PAGES,
    MAX_VRABOTUVANJE_RESPONSE_BYTES,
    MAX_VRABOTUVANJE_SCAN_BYTES,
    MAX_VRABOTUVANJE_SCAN_SECONDS,
    VRABOTUVANJE_HOST,
    VRABOTUVANJE_LABEL,
    VRABOTUVANJE_LISTING_PATH,
    VRABOTUVANJE_PAGE_DELAY_SECONDS,
    VRABOTUVANJE_PAGE_SIZE,
    VRABOTUVANJE_SEARCH_URL,
    VRABOTUVANJE_TENANT_HEADER,
)
from rss2discord.providers.vrabotuvanje.models import VrabotuvanjeJob, VrabotuvanjePage
from rss2discord.transports.paced_scan import PacedScan, PacedScanLimits

logger = logging.getLogger(__name__)

SCAN_LIMITS: Final = PacedScanLimits(
    label=VRABOTUVANJE_LABEL,
    max_seconds=MAX_VRABOTUVANJE_SCAN_SECONDS,
    max_bytes=MAX_VRABOTUVANJE_SCAN_BYTES,
    max_response_bytes=MAX_VRABOTUVANJE_RESPONSE_BYTES,
    accept="application/json",
    extra_headers=(VRABOTUVANJE_TENANT_HEADER,),
)
_PAGING_PARAMETERS: Final = frozenset({"page", "limit"})


def search_filters(url: str) -> list[tuple[str, str]]:
    """Return the search filters of a ``/rabotni-mesta`` listing URL."""
    try:
        parts = urlsplit(url)
        query = parse_qsl(parts.query, keep_blank_values=True)
    except ValueError:
        raise FeedFetchError(VRABOTUVANJE_LABEL, "InvalidUrl") from None
    if (
        parts.scheme != "https"
        or parts.hostname != VRABOTUVANJE_HOST
        or parts.port is not None
        or parts.username is not None
        or parts.path.rstrip("/") != VRABOTUVANJE_LISTING_PATH
        or parts.fragment
    ):
        raise FeedFetchError(VRABOTUVANJE_LABEL, "InvalidUrl")
    return [(key, value) for key, value in query if key not in _PAGING_PARAMETERS]


class VrabotuvanjeClient:
    def __init__(self, sleep: Callable[[float], None] = time.sleep) -> None:
        self._sleep = sleep

    def fetch_jobs(
        self,
        url: str,
        is_shutdown_requested: Callable[[], bool] = lambda: False,
    ) -> list[VrabotuvanjeJob]:
        filters = search_filters(url)
        scan = PacedScan(SCAN_LIMITS, is_shutdown_requested, self._sleep)
        jobs: dict[str, VrabotuvanjeJob] = {}
        page_number = 1
        while True:
            query = urlencode(
                [*filters, ("page", page_number), ("limit", VRABOTUVANJE_PAGE_SIZE)],
            )
            page = parse_page(scan.fetch(f"{VRABOTUVANJE_SEARCH_URL}?{query}"))
            for job in parse_jobs(page):
                # A job can appear in several groups; keep its first copy.
                jobs.setdefault(job.id, job)
            if page_number >= page.total_pages:
                return list(jobs.values())
            if page_number >= MAX_VRABOTUVANJE_PAGES:
                logger.warning(
                    "Vrabotuvanje.com.mk search has more than %d pages; "
                    "first pages only",
                    MAX_VRABOTUVANJE_PAGES,
                )
                return list(jobs.values())
            page_number += 1
            scan.pause(VRABOTUVANJE_PAGE_DELAY_SECONDS)


def parse_page(content: bytes) -> VrabotuvanjePage:
    try:
        return VrabotuvanjePage.model_validate(json.loads(content))
    except ValueError, ValidationError:
        raise FeedFetchError(VRABOTUVANJE_LABEL, "InvalidResponse") from None


def parse_jobs(page: VrabotuvanjePage) -> list[VrabotuvanjeJob]:
    """Validate a page's jobs, skipping (and logging) malformed ones."""
    jobs: list[VrabotuvanjeJob] = []
    skipped = 0
    for group in page.items:
        for raw in group.jobs:
            try:
                jobs.append(VrabotuvanjeJob.model_validate(raw))
            except ValidationError:
                skipped += 1
    if skipped:
        logger.warning("Skipped %d malformed Vrabotuvanje.com.mk jobs", skipped)
    return jobs
