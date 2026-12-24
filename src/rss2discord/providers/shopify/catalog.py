"""Bounded complete-catalog traversal of a public Shopify storefront."""

import json
import logging
import re
import time
from collections.abc import Callable
from dataclasses import replace
from datetime import UTC, datetime
from ipaddress import ip_address
from itertools import pairwise
from typing import Final
from urllib.parse import urlencode, urlsplit, urlunsplit

from pydantic import ValidationError

from rss2discord.providers.catalog_dedupe import append_unique_products
from rss2discord.providers.shopify.bounds import (
    MAX_SHOPIFY_CATALOG_SCAN_SECONDS,
    MAX_SHOPIFY_PAGES,
    MAX_SHOPIFY_RESPONSE_BYTES,
    MAX_SHOPIFY_RESPONSE_SECONDS,
    MAX_SHOPIFY_SCAN_BYTES,
    MAX_SHOPIFY_SCAN_SECONDS,
    MAX_SHOPIFY_VARIANTS,
    SHOPIFY_CATALOG_THROTTLE_RETRIES,
    SHOPIFY_DISCOVERY_WINDOW,
    SHOPIFY_LABEL,
    SHOPIFY_PAGE_DELAY_SECONDS,
    SHOPIFY_PAGE_SIZE,
    ShopifyStore,
)
from rss2discord.providers.shopify.models import (
    RawShopifyProduct,
    ShopifyProduct,
    build_product,
)
from rss2discord.retries import FetchRetryPolicy
from rss2discord.transports.base import FeedFetchError
from rss2discord.transports.paced_scan import PacedScan, PacedScanLimits

logger = logging.getLogger(__name__)

_COLLECTION_PATH_RE: Final = re.compile(r"/collections/[a-z0-9][a-z0-9_-]{0,254}")
_CURRENCY_RE: Final = re.compile(r"[A-Z]{3}")


def normalize_store_url(url: str) -> ShopifyStore:
    """Validate one HTTPS storefront root or ``/collections/<handle>`` URL."""
    try:
        parsed = urlsplit(url)
        port = parsed.port
    except ValueError:
        raise FeedFetchError(SHOPIFY_LABEL, "InvalidUrl") from None
    hostname = parsed.hostname
    path = parsed.path.rstrip("/")
    if (
        parsed.scheme != "https"
        or hostname is None
        or port not in {None, 443}
        or parsed.username is not None
        or parsed.password is not None
        or parsed.query
        or parsed.fragment
        or _is_forbidden_hostname(hostname)
        or (path and _COLLECTION_PATH_RE.fullmatch(path) is None)
    ):
        raise FeedFetchError(SHOPIFY_LABEL, "InvalidUrl")
    return ShopifyStore(
        origin=urlunsplit(("https", hostname, "", "", "")),
        hostname=hostname,
        products_path=f"{path}/products.json",
    )


class ShopifyCatalogClient:
    """Fetch every published product of one storefront or collection."""

    def __init__(self, sleep: Callable[[float], None] = time.sleep) -> None:
        self._sleep = sleep

    def fetch_latest_products(
        self,
        url: str,
        is_shutdown_requested: Callable[[], bool] = lambda: False,
    ) -> tuple[ShopifyProduct, ...]:
        """Return recently published products, oldest first, for discovery."""
        products = self._scan_catalog(
            normalize_store_url(url),
            is_shutdown_requested,
            published_since=datetime.now(UTC) - SHOPIFY_DISCOVERY_WINDOW,
        )
        return tuple(
            sorted(
                products,
                key=lambda product: (
                    product.published_at is not None,
                    product.published_at.timestamp() if product.published_at else 0,
                ),
            ),
        )

    def fetch_catalog(
        self,
        url: str,
        *,
        retry_policy: FetchRetryPolicy,
        is_shutdown_requested: Callable[[], bool],
    ) -> tuple[ShopifyProduct, ...]:
        """Fetch the complete catalog, restarting every retry from page one."""
        store = normalize_store_url(url)

        def scan() -> tuple[ShopifyProduct, ...]:
            try:
                return self._scan_catalog(
                    store,
                    is_shutdown_requested,
                    limits=_CATALOG_SCAN_LIMITS,
                )
            except FeedFetchError as error:
                # Timed refusals were already waited out in place; starting
                # over would only add more requests.
                if error.status_code == 429 and error.retry_after is not None:
                    error.retries_exhausted = True
                raise

        return retry_policy.execute(scan)

    def _scan_catalog(
        self,
        store: ShopifyStore,
        is_shutdown_requested: Callable[[], bool],
        *,
        published_since: datetime | None = None,
        limits: PacedScanLimits | None = None,
    ) -> tuple[ShopifyProduct, ...]:
        """Read every page, or stop once a newest-first listing is old enough."""
        scan = _Scan(
            store,
            is_shutdown_requested,
            self._sleep,
            limits or _SCAN_LIMITS,
        )
        currency = scan.fetch_currency()
        products: list[ShopifyProduct] = []
        seen: dict[str, ShopifyProduct] = {}
        variants = 0
        skipped = 0
        for page in range(1, MAX_SHOPIFY_PAGES + 1):
            if page > 1:
                scan.pause(SHOPIFY_PAGE_DELAY_SECONDS)
            raw_products = scan.fetch_products_page(page)
            page_products = _parse_page(raw_products, store, currency)
            skipped += len(raw_products) - len(page_products)
            append_unique_products(
                products,
                seen,
                page_products,
                key=lambda product: product.product_id,
                label=SHOPIFY_LABEL,
                cause="CatalogChanged",
                retryable=True,
            )
            variants += sum(len(product.variants) for product in page_products)
            if variants > MAX_SHOPIFY_VARIANTS:
                raise FeedFetchError(SHOPIFY_LABEL, "VariantLimitExceeded")
            if len(raw_products) < SHOPIFY_PAGE_SIZE or (
                published_since is not None
                and _reaches_back_to(products, published_since)
            ):
                if skipped:
                    logger.warning(
                        "Shopify store %s: skipped %d malformed products",
                        store.hostname,
                        skipped,
                    )
                return tuple(products)
        raise FeedFetchError(SHOPIFY_LABEL, "PageLimitExceeded")


def _reaches_back_to(products: list[ShopifyProduct], since: datetime) -> bool:
    """Whether a newest-first listing has passed the given date.

    A collection can use another order, and then only a full read is safe.
    """
    published = [product.published_at for product in products if product.published_at]
    return (
        len(published) == len(products)
        and bool(published)
        and published[-1] < since
        and all(newer >= older for newer, older in pairwise(published))
    )


def _parse_page(
    raw_products: list[object],
    store: ShopifyStore,
    currency: str,
) -> list[ShopifyProduct]:
    parsed = (_parse_product(raw, store, currency) for raw in raw_products)
    return [product for product in parsed if product is not None]


def _parse_product(
    raw: object,
    store: ShopifyStore,
    currency: str,
) -> ShopifyProduct | None:
    # One malformed product is skipped so it cannot fail the whole catalog.
    try:
        validated = RawShopifyProduct.model_validate(raw)
    except ValidationError:
        return None
    return build_product(validated, store, currency)


_SCAN_LIMITS: Final = PacedScanLimits(
    label=SHOPIFY_LABEL,
    max_seconds=MAX_SHOPIFY_SCAN_SECONDS,
    max_bytes=MAX_SHOPIFY_SCAN_BYTES,
    max_response_bytes=MAX_SHOPIFY_RESPONSE_BYTES,
    accept="application/json",
    response_seconds=MAX_SHOPIFY_RESPONSE_SECONDS,
)
_CATALOG_SCAN_LIMITS: Final = replace(
    _SCAN_LIMITS,
    max_seconds=MAX_SHOPIFY_CATALOG_SCAN_SECONDS,
    throttle_retries=SHOPIFY_CATALOG_THROTTLE_RETRIES,
)


class _Scan(PacedScan):
    """One bounded storefront scan."""

    def __init__(
        self,
        store: ShopifyStore,
        is_shutdown_requested: Callable[[], bool],
        sleep: Callable[[float], None],
        limits: PacedScanLimits,
    ) -> None:
        super().__init__(limits, is_shutdown_requested, sleep)
        self._store = store

    def fetch_currency(self) -> str:
        document = self._get_json(f"{self._store.origin}/meta.json")
        currency = document.get("currency") if isinstance(document, dict) else None
        if not isinstance(currency, str) or not _CURRENCY_RE.fullmatch(currency):
            raise FeedFetchError(SHOPIFY_LABEL, "InvalidResponse")
        return currency

    def fetch_products_page(self, page: int) -> list[object]:
        query = urlencode({"limit": SHOPIFY_PAGE_SIZE, "page": page})
        document = self._get_json(
            f"{self._store.origin}{self._store.products_path}?{query}",
        )
        products = document.get("products") if isinstance(document, dict) else None
        if not isinstance(products, list) or len(products) > SHOPIFY_PAGE_SIZE:
            raise FeedFetchError(SHOPIFY_LABEL, "InvalidResponse")
        return products

    def _get_json(self, url: str) -> object:
        try:
            return json.loads(self.fetch(url))
        except ValueError:
            raise FeedFetchError(SHOPIFY_LABEL, "InvalidResponse") from None


def _is_forbidden_hostname(hostname: str) -> bool:
    lowered = hostname.lower()
    if lowered == "localhost" or lowered.endswith(".localhost"):
        return True
    try:
        ip_address(lowered)
    except ValueError:
        return False
    return True
