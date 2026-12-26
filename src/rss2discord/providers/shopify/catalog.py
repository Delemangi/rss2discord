"""Bounded complete-catalog traversal through Shopify's public Storefront API.

The API answers without a key. The older ``products.json`` listing is limited
per store, so a busy store can refuse every request to it for hours.
"""

import json
import logging
import re
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Final
from urllib.parse import urlencode, urlsplit, urlunsplit

from pydantic import JsonValue, ValidationError

from rss2discord.providers.catalog_dedupe import append_unique_products
from rss2discord.providers.shopify.bounds import (
    MAX_SHOPIFY_PAGES,
    MAX_SHOPIFY_RESPONSE_BYTES,
    MAX_SHOPIFY_RESPONSE_SECONDS,
    MAX_SHOPIFY_SCAN_BYTES,
    MAX_SHOPIFY_SCAN_SECONDS,
    MAX_SHOPIFY_VARIANTS,
    SHOPIFY_API_VERSION,
    SHOPIFY_LABEL,
    SHOPIFY_PAGE_DELAY_SECONDS,
    SHOPIFY_PAGE_SIZE,
    SHOPIFY_VARIANTS_PER_PRODUCT,
    ShopifyStore,
)
from rss2discord.providers.shopify.models import (
    RawShopifyProduct,
    ShopifyProduct,
    StorefrontResponse,
    build_product,
)
from rss2discord.retries import FetchRetryPolicy
from rss2discord.transports.base import FeedFetchError
from rss2discord.transports.paced_scan import PacedScan, PacedScanLimits
from rss2discord.url_normalization import is_local_or_ip_hostname

logger = logging.getLogger(__name__)

_COLLECTION_PATH_RE: Final = re.compile(r"/collections/([a-z0-9][a-z0-9_-]{0,254})")
_PRODUCTS_FIELDS: Final = """
products(first: $first, after: $after) {
  pageInfo { hasNextPage endCursor }
  nodes {
    id title handle publishedAt vendor productType
    images(first: 1) { nodes { url } }
    variants(first: $variants) {
      nodes {
        id title sku availableForSale
        price { amount }
        compareAtPrice { amount }
      }
    }
  }
}
"""
_CURRENCY_FIELDS: Final = "shop { paymentSettings { currencyCode } }"
_STORE_QUERY: Final = (
    "query($first: Int!, $after: String, $variants: Int!) {"
    f"{_CURRENCY_FIELDS} {_PRODUCTS_FIELDS}}}"
)
_COLLECTION_QUERY: Final = (
    "query($first: Int!, $after: String, $variants: Int!, $handle: String!) {"
    f"{_CURRENCY_FIELDS} collection(handle: $handle) {{{_PRODUCTS_FIELDS}}}}}"
)


def normalize_store_url(url: str) -> ShopifyStore:
    """Validate one HTTPS storefront root or ``/collections/<handle>`` URL."""
    try:
        parsed = urlsplit(url)
        port = parsed.port
    except ValueError:
        raise FeedFetchError(SHOPIFY_LABEL, "InvalidUrl") from None
    hostname = parsed.hostname
    path = parsed.path.rstrip("/")
    collection = _COLLECTION_PATH_RE.fullmatch(path)
    if (
        parsed.scheme != "https"
        or hostname is None
        or port not in {None, 443}
        or parsed.username is not None
        or parsed.password is not None
        or parsed.query
        or parsed.fragment
        or is_local_or_ip_hostname(hostname)
        or (path and collection is None)
    ):
        raise FeedFetchError(SHOPIFY_LABEL, "InvalidUrl")
    return ShopifyStore(
        origin=urlunsplit(("https", hostname, "", "", "")),
        hostname=hostname,
        collection=collection[1] if collection is not None else None,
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
        """Return every product, oldest first, for discovery."""
        products = self._scan_catalog(normalize_store_url(url), is_shutdown_requested)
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
        return retry_policy.execute(
            lambda: self._scan_catalog(store, is_shutdown_requested),
        )

    def _scan_catalog(
        self,
        store: ShopifyStore,
        is_shutdown_requested: Callable[[], bool],
    ) -> tuple[ShopifyProduct, ...]:
        scan = PacedScan(_SCAN_LIMITS, is_shutdown_requested, self._sleep)
        products: list[ShopifyProduct] = []
        seen: dict[str, ShopifyProduct] = {}
        variants = 0
        skipped = 0
        cursor: str | None = None
        for page_number in range(MAX_SHOPIFY_PAGES):
            if page_number:
                scan.pause(SHOPIFY_PAGE_DELAY_SECONDS)
            page = _parse_page(scan.fetch(_page_url(store, cursor)), store)
            skipped += page.skipped
            append_unique_products(
                products,
                seen,
                page.products,
                key=lambda product: product.product_id,
                label=SHOPIFY_LABEL,
                cause="CatalogChanged",
                retryable=True,
            )
            variants += sum(len(product.variants) for product in page.products)
            if variants > MAX_SHOPIFY_VARIANTS:
                raise FeedFetchError(SHOPIFY_LABEL, "VariantLimitExceeded")
            if page.next_cursor is None:
                if skipped:
                    logger.warning(
                        "Shopify store %s: skipped %d malformed products",
                        store.hostname,
                        skipped,
                    )
                return tuple(products)
            cursor = page.next_cursor
        raise FeedFetchError(SHOPIFY_LABEL, "PageLimitExceeded")


@dataclass(frozen=True, slots=True)
class _Page:
    products: list[ShopifyProduct]
    skipped: int
    next_cursor: str | None


def _page_url(store: ShopifyStore, cursor: str | None) -> str:
    variables: dict[str, object] = {
        "first": SHOPIFY_PAGE_SIZE,
        "after": cursor,
        "variants": SHOPIFY_VARIANTS_PER_PRODUCT,
    }
    query = _STORE_QUERY
    if store.collection is not None:
        query = _COLLECTION_QUERY
        variables["handle"] = store.collection
    parameters = urlencode(
        {"query": " ".join(query.split()), "variables": json.dumps(variables)},
    )
    return f"{store.origin}/api/{SHOPIFY_API_VERSION}/graphql.json?{parameters}"


def _parse_page(content: bytes, store: ShopifyStore) -> _Page:
    try:
        response = StorefrontResponse.model_validate_json(content)
    except ValidationError:
        raise FeedFetchError(SHOPIFY_LABEL, "InvalidResponse") from None
    if response.errors:
        # Shopify reports its own throttling inside a successful response.
        throttled = any(error.code == "THROTTLED" for error in response.errors)
        raise FeedFetchError(
            SHOPIFY_LABEL,
            "Throttled" if throttled else "QueryRejected",
            retryable=throttled,
        )
    data = response.data
    listing = data.listing(collection=store.collection is not None) if data else None
    if data is None or listing is None:
        raise FeedFetchError(SHOPIFY_LABEL, "InvalidResponse")
    parsed = [
        product
        for node in listing.nodes
        if (product := _parse_product(node, store, data.currency)) is not None
    ]
    return _Page(
        products=parsed,
        skipped=len(listing.nodes) - len(parsed),
        next_cursor=listing.next_cursor,
    )


def _parse_product(
    node: JsonValue,
    store: ShopifyStore,
    currency: str,
) -> ShopifyProduct | None:
    # One malformed product is skipped so it cannot fail the whole catalog.
    try:
        validated = RawShopifyProduct.model_validate(node)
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
