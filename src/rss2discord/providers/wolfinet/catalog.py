"""Bounded HTTP catalog client for the Wolfinet Odoo shop."""

from __future__ import annotations

import time
from collections.abc import Callable
from typing import Final
from urllib.parse import urlsplit

from rss2discord.fetch_errors import FeedFetchError
from rss2discord.providers.paged_catalog import PagedCatalog
from rss2discord.providers.wolfinet.bounds import (
    MAX_WOLFINET_LATEST_PAGES,
    MAX_WOLFINET_PAGES,
    MAX_WOLFINET_PRODUCTS,
    MAX_WOLFINET_RESPONSE_BYTES,
    MAX_WOLFINET_SCAN_BYTES,
    MAX_WOLFINET_SCAN_SECONDS,
    WOLFINET_HOST,
    WOLFINET_INTER_REQUEST_DELAY,
    WOLFINET_LABEL,
    WOLFINET_ORIGIN,
    WOLFINET_SHOP_PATH,
    WOLFINET_USER_AGENT,
)
from rss2discord.providers.wolfinet.models import WolfinetProduct
from rss2discord.providers.wolfinet.parser import parse_wolfinet_page
from rss2discord.retries import FetchRetryPolicy
from rss2discord.transports.paced_scan import PacedScan, PacedScanLimits

__all__ = [
    "WolfinetCatalogClient",
    "page_url",
    "parse_wolfinet_page",
    "validate_wolfinet_url",
]

SCAN_LIMITS: Final = PacedScanLimits(
    label=WOLFINET_LABEL,
    max_seconds=MAX_WOLFINET_SCAN_SECONDS,
    max_bytes=MAX_WOLFINET_SCAN_BYTES,
    max_response_bytes=MAX_WOLFINET_RESPONSE_BYTES,
    accept="text/html",
    user_agent=WOLFINET_USER_AGENT,
)
_NEWEST_SORT: Final = "?order=create_date+desc"


def validate_wolfinet_url(url: str) -> str:
    """Validate the credential-free Wolfinet shop root and canonicalize it."""
    try:
        parsed = urlsplit(url)
        port = parsed.port
    except ValueError:
        raise FeedFetchError(WOLFINET_LABEL, "InvalidUrl") from None
    if (
        parsed.scheme != "https"
        or parsed.hostname != WOLFINET_HOST
        or port is not None
        or parsed.username is not None
        or parsed.password is not None
        or parsed.query
        or parsed.fragment
        or parsed.path.rstrip("/") != WOLFINET_SHOP_PATH
    ):
        raise FeedFetchError(WOLFINET_LABEL, "InvalidUrl")
    return WOLFINET_ORIGIN + WOLFINET_SHOP_PATH


def page_url(base_url: str, page_number: int) -> str:
    """Build the provider-owned newest-first pagination URL for one page."""
    suffix = "" if page_number == 1 else f"/page/{page_number}"
    return f"{base_url}{suffix}{_NEWEST_SORT}"


class WolfinetCatalogClient:
    """Enumerate bounded Wolfinet shop pages in newest-first order."""

    def __init__(self, sleep: Callable[[float], None] = time.sleep) -> None:
        self._sleep = sleep

    def fetch_latest(
        self,
        url: str,
        is_shutdown_requested: Callable[[], bool] = lambda: False,
    ) -> tuple[WolfinetProduct, ...]:
        """Fetch up to two newest-first pages and deduplicate their products."""
        return self._read(
            validate_wolfinet_url(url),
            is_shutdown_requested,
            max_pages=MAX_WOLFINET_LATEST_PAGES,
        )

    def fetch_catalog(
        self,
        url: str,
        *,
        retry_policy: FetchRetryPolicy | None = None,
        is_shutdown_requested: Callable[[], bool] = lambda: False,
    ) -> tuple[WolfinetProduct, ...]:
        """Fetch every page newest-first until the listing ends."""
        base_url = validate_wolfinet_url(url)

        def scan() -> tuple[WolfinetProduct, ...]:
            return self._read(
                base_url,
                is_shutdown_requested,
                max_pages=MAX_WOLFINET_PAGES,
            )

        if retry_policy is None:
            return scan()
        return retry_policy.execute(scan)

    def _read(
        self,
        base_url: str,
        is_shutdown_requested: Callable[[], bool],
        *,
        max_pages: int,
    ) -> tuple[WolfinetProduct, ...]:
        catalog = PagedCatalog(
            label=WOLFINET_LABEL,
            page_url=page_url,
            parse_products=parse_wolfinet_page,
            product_id=lambda product: product.product_id,
            max_products=MAX_WOLFINET_PRODUCTS,
            page_delay=WOLFINET_INTER_REQUEST_DELAY,
        )
        return catalog.read(
            PacedScan(SCAN_LIMITS, is_shutdown_requested, self._sleep),
            base_url,
            max_pages=max_pages,
        )
