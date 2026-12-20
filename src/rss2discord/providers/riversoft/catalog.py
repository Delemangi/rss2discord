"""Bounded, paced RiverSoft category traversal."""

from __future__ import annotations

import time
from collections.abc import Callable
from datetime import UTC, datetime
from math import ceil
from typing import Final

from bs4 import BeautifulSoup

from rss2discord.fetch_errors import FeedFetchError
from rss2discord.providers.riversoft.bounds import (
    MAX_RIVERSOFT_PRODUCTS,
    MAX_RIVERSOFT_RESPONSE_BYTES,
    MAX_RIVERSOFT_SCAN_BYTES,
    MAX_RIVERSOFT_SCAN_SECONDS,
    RIVERSOFT_LABEL,
    RIVERSOFT_NEWEST_SORT,
    RIVERSOFT_PAGE_DELAY_SECONDS,
    RIVERSOFT_PAGE_SIZE,
    RIVERSOFT_STABLE_SORT,
)
from rss2discord.providers.riversoft.models import RiverSoftProduct
from rss2discord.providers.riversoft.parser import (
    HTML_PARSER,
    listing_page_url,
    parse_products,
    parse_total_products,
    validate_category_url,
)
from rss2discord.retries import FetchRetryPolicy
from rss2discord.transports.paced_scan import PacedScan, PacedScanLimits

SCAN_LIMITS: Final = PacedScanLimits(
    label=RIVERSOFT_LABEL,
    max_seconds=MAX_RIVERSOFT_SCAN_SECONDS,
    max_bytes=MAX_RIVERSOFT_SCAN_BYTES,
    max_response_bytes=MAX_RIVERSOFT_RESPONSE_BYTES,
    accept="text/html",
)


class RiverSoftCatalogClient:
    """Read a category's newest page for discovery or all pages for prices."""

    def __init__(self, sleep: Callable[[float], None] = time.sleep) -> None:
        self._sleep = sleep

    def fetch_latest_products(
        self,
        url: str,
        is_shutdown_requested: Callable[[], bool] = lambda: False,
    ) -> tuple[RiverSoftProduct, ...]:
        root = validate_category_url(url)
        scan = PacedScan(SCAN_LIMITS, is_shutdown_requested, self._sleep)
        return self._scan(root, scan, sort=RIVERSOFT_NEWEST_SORT, max_pages=1)

    def fetch_catalog(
        self,
        url: str,
        *,
        retry_policy: FetchRetryPolicy,
        is_shutdown_requested: Callable[[], bool],
    ) -> tuple[RiverSoftProduct, ...]:
        """Fetch the whole category, restarting each retry from page one."""
        root = validate_category_url(url)
        return retry_policy.execute(
            lambda: self._scan(
                root,
                PacedScan(SCAN_LIMITS, is_shutdown_requested, self._sleep),
                sort=RIVERSOFT_STABLE_SORT,
                max_pages=None,
            ),
        )

    def _scan(
        self,
        root: str,
        scan: PacedScan,
        *,
        sort: str,
        max_pages: int | None,
    ) -> tuple[RiverSoftProduct, ...]:
        observed_at = datetime.now(UTC)
        products: list[RiverSoftProduct] = []
        seen: set[str] = set()
        total: int | None = None
        page_count = 1
        page = 1
        while page <= page_count:
            if page > 1:
                scan.pause(RIVERSOFT_PAGE_DELAY_SECONDS)
            document = BeautifulSoup(
                scan.fetch(listing_page_url(root, page, sort=sort)),
                HTML_PARSER,
            )
            page_total = parse_total_products(document)
            if page_total is None:
                raise FeedFetchError(RIVERSOFT_LABEL, "NotAListing")
            if total is None:
                if page_total > MAX_RIVERSOFT_PRODUCTS:
                    raise FeedFetchError(RIVERSOFT_LABEL, "ProductLimitExceeded")
                total = page_total
                page_count = min(
                    ceil(total / RIVERSOFT_PAGE_SIZE),
                    max_pages or ceil(total / RIVERSOFT_PAGE_SIZE),
                )
            elif page_total != total:
                raise FeedFetchError(RIVERSOFT_LABEL, "CatalogChanged", retryable=True)
            tile_count, page_products = parse_products(
                document,
                observed_at=observed_at,
            )
            expected = min(
                RIVERSOFT_PAGE_SIZE,
                total - (page - 1) * RIVERSOFT_PAGE_SIZE,
            )
            if tile_count != expected:
                raise FeedFetchError(
                    RIVERSOFT_LABEL,
                    "IncompleteCatalog",
                    retryable=True,
                )
            for product in page_products:
                if product.product_id in seen:
                    # The listing shifted between pages during the scan.
                    raise FeedFetchError(
                        RIVERSOFT_LABEL,
                        "CatalogChanged",
                        retryable=True,
                    )
                seen.add(product.product_id)
                products.append(product)
            page += 1
        return tuple(products)
