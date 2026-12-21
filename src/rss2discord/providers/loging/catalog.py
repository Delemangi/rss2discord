"""Bounded, paced Loging category traversal."""

from __future__ import annotations

import time
from collections.abc import Callable
from datetime import UTC, datetime
from math import ceil
from typing import Final

from bs4 import BeautifulSoup

from rss2discord.fetch_errors import FeedFetchError
from rss2discord.providers.catalog_dedupe import append_unique_products
from rss2discord.providers.loging.bounds import (
    LOGING_LABEL,
    LOGING_NEWEST_SORT,
    LOGING_PAGE_DELAY_SECONDS,
    LOGING_STABLE_SORT,
    MAX_LOGING_PAGES,
    MAX_LOGING_PRODUCTS,
    MAX_LOGING_RESPONSE_BYTES,
    MAX_LOGING_SCAN_BYTES,
    MAX_LOGING_SCAN_SECONDS,
)
from rss2discord.providers.loging.models import LogingProduct, RawLogingListing
from rss2discord.providers.loging.parser import (
    HTML_PARSER,
    build_product,
    listing_page_url,
    parse_listing,
    validate_category_url,
)
from rss2discord.providers.tolerant_items import valid_items
from rss2discord.retries import FetchRetryPolicy
from rss2discord.transports.paced_scan import PacedScan, PacedScanLimits

SCAN_LIMITS: Final = PacedScanLimits(
    label=LOGING_LABEL,
    max_seconds=MAX_LOGING_SCAN_SECONDS,
    max_bytes=MAX_LOGING_SCAN_BYTES,
    max_response_bytes=MAX_LOGING_RESPONSE_BYTES,
    accept="text/html",
)


class LogingCatalogClient:
    """Read a category's newest page for discovery or all pages for prices."""

    def __init__(self, sleep: Callable[[float], None] = time.sleep) -> None:
        self._sleep = sleep

    def fetch_latest_products(
        self,
        url: str,
        is_shutdown_requested: Callable[[], bool] = lambda: False,
    ) -> tuple[LogingProduct, ...]:
        root, category_id = validate_category_url(url)
        scan = PacedScan(SCAN_LIMITS, is_shutdown_requested, self._sleep)
        return _scan(root, category_id, scan, sort=LOGING_NEWEST_SORT, max_pages=1)

    def fetch_catalog(
        self,
        url: str,
        *,
        retry_policy: FetchRetryPolicy,
        is_shutdown_requested: Callable[[], bool],
    ) -> tuple[LogingProduct, ...]:
        """Fetch the whole category, restarting each retry from page one."""
        root, category_id = validate_category_url(url)
        return retry_policy.execute(
            lambda: _scan(
                root,
                category_id,
                PacedScan(SCAN_LIMITS, is_shutdown_requested, self._sleep),
                sort=LOGING_STABLE_SORT,
                max_pages=None,
            ),
        )


def _scan(
    root: str,
    category_id: int,
    scan: PacedScan,
    *,
    sort: tuple[str, str],
    max_pages: int | None,
) -> tuple[LogingProduct, ...]:
    observed_at = datetime.now(UTC)
    products: list[LogingProduct] = []
    seen: dict[str, LogingProduct] = {}
    first: RawLogingListing | None = None
    stop = page = 1
    while page <= stop:
        if page > 1:
            scan.pause(LOGING_PAGE_DELAY_SECONDS)
        listing = parse_listing(
            BeautifulSoup(
                scan.fetch(listing_page_url(root, page, sort=sort)).decode(
                    "utf-8",
                    errors="replace",
                ),
                HTML_PARSER,
            ),
            category_id=category_id,
        )
        if first is None:
            first = listing
            page_count = _page_count(listing)
            stop = min(page_count, max_pages or page_count)
        elif (listing.total, listing.size) != (first.total, first.size):
            raise FeedFetchError(LOGING_LABEL, "CatalogChanged", retryable=True)
        _check_page(listing, page=page)
        built = (
            build_product(raw, observed_at=observed_at)
            for raw in valid_items(listing.products)
        )
        # A repeated product means the listing shifted during the scan.
        append_unique_products(
            products,
            seen,
            [product for product in built if product is not None],
            key=lambda product: product.product_id,
            label=LOGING_LABEL,
            cause="CatalogChanged",
            retryable=True,
        )
        page += 1
    return tuple(products)


def _page_count(listing: RawLogingListing) -> int:
    if listing.total > MAX_LOGING_PRODUCTS:
        raise FeedFetchError(LOGING_LABEL, "ProductLimitExceeded")
    pages = max(1, ceil(listing.total / listing.size))
    if pages > MAX_LOGING_PAGES:
        raise FeedFetchError(LOGING_LABEL, "PageLimitExceeded")
    return pages


def _check_page(listing: RawLogingListing, *, page: int) -> None:
    """Each page holds a full page of products, or the remainder on the last."""
    expected = max(0, min(listing.size, listing.total - (page - 1) * listing.size))
    if listing.page != page or len(listing.products) != expected:
        raise FeedFetchError(LOGING_LABEL, "IncompleteCatalog", retryable=True)
