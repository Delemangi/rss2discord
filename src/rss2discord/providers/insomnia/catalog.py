"""Bounded Insomnia category reads: one request returns a whole category."""

from __future__ import annotations

import time
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Final

from bs4 import BeautifulSoup

from rss2discord.fetch_errors import FeedFetchError
from rss2discord.providers.catalog_dedupe import append_unique_products
from rss2discord.providers.insomnia.bounds import (
    INSOMNIA_LABEL,
    INSOMNIA_RESPONSE_SECONDS,
    MAX_INSOMNIA_PRODUCTS,
    MAX_INSOMNIA_RESPONSE_BYTES,
    MAX_INSOMNIA_SCAN_SECONDS,
)
from rss2discord.providers.insomnia.models import InsomniaProduct
from rss2discord.providers.insomnia.parser import (
    HTML_PARSER,
    parse_products,
    parse_total_products,
    validate_category_url,
    whole_category_url,
)
from rss2discord.retries import FetchRetryPolicy
from rss2discord.transports.paced_scan import PacedScan, PacedScanLimits

SCAN_LIMITS: Final = PacedScanLimits(
    label=INSOMNIA_LABEL,
    max_seconds=MAX_INSOMNIA_SCAN_SECONDS,
    max_bytes=MAX_INSOMNIA_RESPONSE_BYTES,
    max_response_bytes=MAX_INSOMNIA_RESPONSE_BYTES,
    accept="text/html",
    response_seconds=INSOMNIA_RESPONSE_SECONDS,
)


class InsomniaCatalogClient:
    """Read every product of one category."""

    def __init__(self, sleep: Callable[[float], None] = time.sleep) -> None:
        self._sleep = sleep

    def fetch_products(
        self,
        url: str,
        is_shutdown_requested: Callable[[], bool] = lambda: False,
    ) -> tuple[InsomniaProduct, ...]:
        root = validate_category_url(url)
        scan = PacedScan(SCAN_LIMITS, is_shutdown_requested, self._sleep)
        observed_at = datetime.now(UTC)
        content = scan.fetch(whole_category_url(root))
        document = BeautifulSoup(
            content.decode("utf-8", errors="replace"),
            HTML_PARSER,
        )
        total = parse_total_products(document)
        if total is None:
            raise FeedFetchError(INSOMNIA_LABEL, "NotAListing")
        if total > MAX_INSOMNIA_PRODUCTS:
            raise FeedFetchError(INSOMNIA_LABEL, "ProductLimitExceeded")
        card_count, page_products = parse_products(document, observed_at=observed_at)
        if card_count != total:
            raise FeedFetchError(INSOMNIA_LABEL, "IncompleteCatalog", retryable=True)
        products: list[InsomniaProduct] = []
        append_unique_products(
            products,
            {},
            page_products,
            key=lambda product: product.product_id,
            label=INSOMNIA_LABEL,
        )
        return tuple(products)

    def fetch_catalog(
        self,
        url: str,
        *,
        retry_policy: FetchRetryPolicy,
        is_shutdown_requested: Callable[[], bool],
    ) -> tuple[InsomniaProduct, ...]:
        return retry_policy.execute(
            lambda: self.fetch_products(url, is_shutdown_requested),
        )
