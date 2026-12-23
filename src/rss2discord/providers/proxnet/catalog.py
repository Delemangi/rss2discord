"""Bounded HTTP catalog client for PROXNet category pages."""

from __future__ import annotations

import time
from collections.abc import Callable
from typing import Final
from urllib.parse import urlsplit

from rss2discord.fetch_errors import FeedFetchError
from rss2discord.providers.paged_catalog import PagedCatalog
from rss2discord.providers.proxnet.bounds import (
    MAX_PROXNET_LATEST_PAGES,
    MAX_PROXNET_PAGES,
    MAX_PROXNET_PRODUCTS,
    MAX_PROXNET_RESPONSE_BYTES,
    MAX_PROXNET_SCAN_BYTES,
    MAX_PROXNET_SCAN_SECONDS,
    PROXNET_CATEGORY_PATH_PREFIX,
    PROXNET_HOST,
    PROXNET_INTER_REQUEST_DELAY,
    PROXNET_LABEL,
    PROXNET_PRODUCTS_PER_PAGE,
)
from rss2discord.providers.proxnet.models import ProxnetPage, ProxnetProduct
from rss2discord.providers.proxnet.parser import parse_proxnet_page
from rss2discord.retries import FetchRetryPolicy
from rss2discord.transports.paced_scan import PacedScan, PacedScanLimits

__all__ = [
    "ProxnetCatalogClient",
    "page_url",
    "parse_proxnet_page",
    "validate_proxnet_url",
]

SCAN_LIMITS: Final = PacedScanLimits(
    label=PROXNET_LABEL,
    max_seconds=MAX_PROXNET_SCAN_SECONDS,
    max_bytes=MAX_PROXNET_SCAN_BYTES,
    max_response_bytes=MAX_PROXNET_RESPONSE_BYTES,
    accept="text/html",
)
_ALLOWED_HOSTS: Final = frozenset({"www.proxnet.mk", "proxnet.mk"})
_RESERVED_CATEGORY_SLUGS: Final = frozenset(
    {
        "account",
        "addresses",
        "authentication",
        "cart",
        "contact-us",
        "discount",
        "guest-tracking",
        "identity",
        "login",
        "module",
        "my-account",
        "order",
        "order-confirmation",
        "password",
        "prices-drop",
        "registration",
        "search",
        "sitemap",
        "stores",
    },
)


def validate_proxnet_url(url: str) -> str:
    """Validate one credential-free PROXNet category URL and canonicalize it."""
    try:
        parsed = urlsplit(url)
        port = parsed.port
    except ValueError:
        raise FeedFetchError(PROXNET_LABEL, "InvalidUrl") from None
    path = parsed.path.rstrip("/")
    category = path.removeprefix(PROXNET_CATEGORY_PATH_PREFIX)
    if (
        parsed.scheme != "https"
        or parsed.hostname not in _ALLOWED_HOSTS
        or port is not None
        or parsed.username is not None
        or parsed.password is not None
        or parsed.fragment
        or not path.startswith(PROXNET_CATEGORY_PATH_PREFIX)
        or "/" in category
        or not _is_category_slug(category)
        or category in _RESERVED_CATEGORY_SLUGS
        or path.casefold().endswith(".html")
    ):
        raise FeedFetchError(PROXNET_LABEL, "InvalidUrl")
    return f"https://{PROXNET_HOST}{path}"


def _is_category_slug(value: str) -> bool:
    if not value:
        return False
    return all(
        part.isascii() and part.isalnum() and (part.islower() or part.isdigit())
        for part in value.split("-")
    )


def page_url(base_url: str, page_number: int) -> str:
    """Build the provider-owned newest-first pagination query for one page."""
    return (
        f"{base_url}?orderby=date_add&orderway=desc"
        f"&n={PROXNET_PRODUCTS_PER_PAGE}&p={page_number}"
    )


class ProxnetCatalogClient:
    """Enumerate bounded PROXNet category pages in newest-first order."""

    def __init__(self, sleep: Callable[[float], None] = time.sleep) -> None:
        self._sleep = sleep

    def fetch_latest(
        self,
        url: str,
        is_shutdown_requested: Callable[[], bool] = lambda: False,
    ) -> ProxnetPage:
        """Fetch up to two newest-first pages and deduplicate their products."""
        base_url = validate_proxnet_url(url)
        titles: list[str] = []
        products = self._read(
            base_url,
            is_shutdown_requested,
            max_pages=MAX_PROXNET_LATEST_PAGES,
            titles=titles,
        )
        return ProxnetPage(products=products, title=titles[0])

    def fetch_catalog(
        self,
        url: str,
        *,
        retry_policy: FetchRetryPolicy | None = None,
        is_shutdown_requested: Callable[[], bool] = lambda: False,
    ) -> tuple[ProxnetProduct, ...]:
        """Fetch every page newest-first until the listing ends."""
        base_url = validate_proxnet_url(url)

        def scan() -> tuple[ProxnetProduct, ...]:
            return self._read(
                base_url,
                is_shutdown_requested,
                max_pages=MAX_PROXNET_PAGES,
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
        titles: list[str] | None = None,
    ) -> tuple[ProxnetProduct, ...]:
        def parse_products(html: str) -> tuple[ProxnetProduct, ...]:
            page = parse_proxnet_page(html)
            if titles is not None:
                titles.append(page.title)
            return page.products

        catalog = PagedCatalog(
            label=PROXNET_LABEL,
            page_url=page_url,
            parse_products=parse_products,
            product_id=lambda product: product.product_id,
            max_products=MAX_PROXNET_PRODUCTS,
            page_delay=PROXNET_INTER_REQUEST_DELAY,
        )
        return catalog.read(
            PacedScan(SCAN_LIMITS, is_shutdown_requested, self._sleep),
            base_url,
            max_pages=max_pages,
        )
