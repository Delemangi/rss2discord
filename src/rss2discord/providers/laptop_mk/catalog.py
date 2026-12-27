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
    COMPUTER_MK_PAGE_DELAY_SECONDS,
    LAPTOP_MK_DISCOVERY_LIMIT,
    LAPTOP_MK_LABEL,
    LAPTOP_MK_NEWEST_SORT,
    LAPTOP_MK_RESPONSE_SECONDS,
    LAPTOP_MK_STABLE_SORT,
    MAX_COMPUTER_MK_PAGES,
    MAX_LAPTOP_MK_PRODUCTS,
    MAX_LAPTOP_MK_RESPONSE_BYTES,
    MAX_LAPTOP_MK_SCAN_BYTES,
    MAX_LAPTOP_MK_SCAN_SECONDS,
)
from rss2discord.providers.laptop_mk.models import LaptopMkProduct
from rss2discord.providers.laptop_mk.parser import (
    HTML_PARSER,
    in_stock_page_url,
    is_paged_shop,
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
        scan = PacedScan(SCAN_LIMITS, is_shutdown_requested, self._sleep)
        if is_paged_shop(root):
            return self._read_pages(scan, root)
        return self._read(
            scan,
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
        """Fetch the whole category in as few bounded requests as allowed."""
        root = validate_category_url(url)
        if is_paged_shop(root):
            return retry_policy.execute(
                lambda: self._read_pages(
                    PacedScan(SCAN_LIMITS, is_shutdown_requested, self._sleep),
                    root,
                ),
            )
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
    def _read_pages(scan: PacedScan, root: str) -> tuple[LaptopMkProduct, ...]:
        """Read every page of a category's products in stock."""
        products: dict[str, LaptopMkProduct] = {}
        cards_read = 0
        for page in range(1, MAX_COMPUTER_MK_PAGES + 1):
            if page > 1:
                scan.pause(COMPUTER_MK_PAGE_DELAY_SECONDS)
            total, card_count, page_products = _read_page(
                scan,
                in_stock_page_url(root, page),
            )
            # A product that moves between pages mid-scan can appear twice.
            products.update((item.product_id, item) for item in page_products)
            cards_read += card_count
            if cards_read >= total:
                return tuple(products.values())
            if card_count == 0:
                break
        raise FeedFetchError(LAPTOP_MK_LABEL, "IncompleteCatalog", retryable=True)

    @staticmethod
    def _read(scan: PacedScan, url: str, *, limit: int) -> tuple[LaptopMkProduct, ...]:
        total, card_count, page_products = _read_page(scan, url)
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


def _read_page(scan: PacedScan, url: str) -> tuple[int, int, list[LaptopMkProduct]]:
    """Return the category's total, the page's card count and its products."""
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
    card_count, products = parse_products(document, observed_at=observed_at)
    return total, card_count, products
