"""Bounded, paced Phones.mk listing traversal."""

from __future__ import annotations

import time
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Final

from bs4 import BeautifulSoup

from rss2discord.fetch_errors import FeedFetchError
from rss2discord.providers.catalog_dedupe import append_unique_products
from rss2discord.providers.phones_mk.bounds import (
    MAX_PHONES_MK_PAGES,
    MAX_PHONES_MK_RESPONSE_BYTES,
    MAX_PHONES_MK_SCAN_BYTES,
    MAX_PHONES_MK_SCAN_SECONDS,
    PHONES_MK_DISCOVERY_PAGES,
    PHONES_MK_LABEL,
    PHONES_MK_NEWEST_SORT,
    PHONES_MK_PAGE_DELAY_SECONDS,
    PHONES_MK_PAGE_SIZE,
)
from rss2discord.providers.phones_mk.models import PhonesMkModel
from rss2discord.providers.phones_mk.parser import (
    HTML_PARSER,
    listing_page_url,
    parse_last_page,
    parse_models,
    validate_listing_url,
)
from rss2discord.retries import FetchRetryPolicy
from rss2discord.transports.paced_scan import PacedScan, PacedScanLimits

SCAN_LIMITS: Final = PacedScanLimits(
    label=PHONES_MK_LABEL,
    max_seconds=MAX_PHONES_MK_SCAN_SECONDS,
    max_bytes=MAX_PHONES_MK_SCAN_BYTES,
    max_response_bytes=MAX_PHONES_MK_RESPONSE_BYTES,
    accept="text/html",
)


class PhonesMkCatalogClient:
    """Read the newest models for discovery or every model for prices."""

    def __init__(self, sleep: Callable[[float], None] = time.sleep) -> None:
        self._sleep = sleep

    def fetch_latest_products(
        self,
        url: str,
        is_shutdown_requested: Callable[[], bool] = lambda: False,
    ) -> tuple[PhonesMkModel, ...]:
        device_type = validate_listing_url(url)
        return self._scan(
            device_type,
            PacedScan(SCAN_LIMITS, is_shutdown_requested, self._sleep),
            sort=PHONES_MK_NEWEST_SORT,
            max_pages=PHONES_MK_DISCOVERY_PAGES,
        )

    def fetch_catalog(
        self,
        url: str,
        *,
        retry_policy: FetchRetryPolicy,
        is_shutdown_requested: Callable[[], bool],
    ) -> tuple[PhonesMkModel, ...]:
        """Fetch every model, restarting each retry from page one."""
        device_type = validate_listing_url(url)
        return retry_policy.execute(
            lambda: self._scan(
                device_type,
                PacedScan(SCAN_LIMITS, is_shutdown_requested, self._sleep),
                sort=None,
                max_pages=None,
            ),
        )

    def _scan(
        self,
        device_type: str | None,
        scan: PacedScan,
        *,
        sort: str | None,
        max_pages: int | None,
    ) -> tuple[PhonesMkModel, ...]:
        observed_at = datetime.now(UTC)
        models: list[PhonesMkModel] = []
        seen: dict[str, PhonesMkModel] = {}
        last_page: int | None = None
        stop = page = 1
        while page <= stop:
            if page > 1:
                scan.pause(PHONES_MK_PAGE_DELAY_SECONDS)
            document = BeautifulSoup(
                scan.fetch(listing_page_url(device_type, page, sort=sort)),
                HTML_PARSER,
            )
            page_last = max(parse_last_page(document), page)
            if last_page is None:
                last_page = _bounded_last_page(page_last)
                stop = min(last_page, max_pages or last_page)
            elif page_last != last_page:
                raise FeedFetchError(PHONES_MK_LABEL, "CatalogChanged", retryable=True)
            card_count, page_models = parse_models(document, observed_at=observed_at)
            _check_card_count(card_count, page=page, last_page=last_page)
            # A repeated model means the listing shifted during the scan.
            append_unique_products(
                models,
                seen,
                page_models,
                key=lambda model: model.model_id,
                label=PHONES_MK_LABEL,
                cause="CatalogChanged",
                retryable=True,
            )
            page += 1
        return tuple(models)


def _bounded_last_page(last_page: int) -> int:
    if last_page > MAX_PHONES_MK_PAGES:
        raise FeedFetchError(PHONES_MK_LABEL, "PageLimitExceeded")
    return last_page


def _check_card_count(card_count: int, *, page: int, last_page: int) -> None:
    """Every page but the last is full; a short page means a lost card."""
    if card_count == 0 or (page < last_page and card_count != PHONES_MK_PAGE_SIZE):
        raise FeedFetchError(PHONES_MK_LABEL, "IncompleteCatalog", retryable=True)
