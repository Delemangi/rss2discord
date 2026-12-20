"""Bounded Laptop.mk category reads: one request returns a whole listing."""

from __future__ import annotations

import time
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Final

from bs4 import BeautifulSoup

from rss2discord.fetch_errors import FeedFetchError
from rss2discord.providers.catalog_dedupe import append_unique_products
from rss2discord.providers.laptop_mk.bounds import (
    LAPTOP_MK_DISCOVERY_LIMIT,
    LAPTOP_MK_LABEL,
    LAPTOP_MK_NEWEST_SORT,
    LAPTOP_MK_RESPONSE_SECONDS,
    LAPTOP_MK_STABLE_SORT,
    MAX_LAPTOP_MK_PRODUCTS,
    MAX_LAPTOP_MK_RESPONSE_BYTES,
    MAX_LAPTOP_MK_SCAN_BYTES,
    MAX_LAPTOP_MK_SCAN_SECONDS,
)
from rss2discord.providers.laptop_mk.models import LaptopMkProduct
from rss2discord.providers.laptop_mk.parser import (
    HTML_PARSER,
    listing_url,
    parse_products,
    parse_total_products,
    validate_category_url,
)
from rss2discord.retries import FetchRetryPolicy
from rss2discord.transports.paced_scan import PacedScan, PacedScanLimits

SCAN_LIMITS: Final = PacedScanLimits(
    label=LAPTOP_MK_LABEL,
    max_seconds=MAX_LAPTOP_MK_SCAN_SECONDS,
    max_bytes=MAX_LAPTOP_MK_SCAN_BYTES,
    max_response_bytes=MAX_LAPTOP_MK_RESPONSE_BYTES,
    accept="text/html",
    response_seconds=LAPTOP_MK_RESPONSE_SECONDS,
)


class LaptopMkCatalogClient:
    """Read a category's newest products or the whole category."""

    def __init__(self, sleep: Callable[[float], None] = time.sleep) -> None:
        self._sleep = sleep

    def fetch_latest_products(
        self,
        url: str,
        is_shutdown_requested: Callable[[], bool] = lambda: False,
    ) -> tuple[LaptopMkProduct, ...]:
        root = validate_category_url(url)
        return self._read(
            PacedScan(SCAN_LIMITS, is_shutdown_requested, self._sleep),
            listing_url(
                root,
                sort=LAPTOP_MK_NEWEST_SORT,
                limit=LAPTOP_MK_DISCOVERY_LIMIT,
            ),
            limit=LAPTOP_MK_DISCOVERY_LIMIT,
        )

    def fetch_catalog(
        self,
        url: str,
        *,
        retry_policy: FetchRetryPolicy,
        is_shutdown_requested: Callable[[], bool],
    ) -> tuple[LaptopMkProduct, ...]:
        """Fetch the whole category in one bounded request."""
        root = validate_category_url(url)
        return retry_policy.execute(
            lambda: self._read(
                PacedScan(SCAN_LIMITS, is_shutdown_requested, self._sleep),
                listing_url(
                    root,
                    sort=LAPTOP_MK_STABLE_SORT,
                    limit=MAX_LAPTOP_MK_PRODUCTS,
                ),
                limit=MAX_LAPTOP_MK_PRODUCTS,
            ),
        )

    @staticmethod
    def _read(scan: PacedScan, url: str, *, limit: int) -> tuple[LaptopMkProduct, ...]:
        observed_at = datetime.now(UTC)
        document = BeautifulSoup(
            # The pages carry stray invalid UTF-8 bytes, which make BeautifulSoup
            # guess a legacy codepage and garble the Cyrillic labels.
            scan.fetch(url).decode("utf-8", errors="replace"),
            HTML_PARSER,
        )
        total = parse_total_products(document)
        if total is None:
            raise FeedFetchError(LAPTOP_MK_LABEL, "NotAListing")
        if total > MAX_LAPTOP_MK_PRODUCTS:
            raise FeedFetchError(LAPTOP_MK_LABEL, "ProductLimitExceeded")
        card_count, page_products = parse_products(document, observed_at=observed_at)
        if card_count != min(total, limit):
            raise FeedFetchError(LAPTOP_MK_LABEL, "IncompleteCatalog", retryable=True)
        products: list[LaptopMkProduct] = []
        append_unique_products(
            products,
            {},
            page_products,
            key=lambda product: product.product_id,
            label=LAPTOP_MK_LABEL,
        )
        return tuple(products)
