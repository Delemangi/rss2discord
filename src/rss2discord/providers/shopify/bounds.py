"""Immutable request and response limits for Shopify storefront scans."""

from dataclasses import dataclass
from typing import Final

SHOPIFY_LABEL: Final = "Shopify"
SHOPIFY_PAGE_SIZE: Final = 250
MAX_SHOPIFY_PAGES: Final = 40
MAX_SHOPIFY_PRODUCTS: Final = SHOPIFY_PAGE_SIZE * MAX_SHOPIFY_PAGES
MAX_SHOPIFY_VARIANTS: Final = 20_000
MAX_SHOPIFY_RESPONSE_BYTES: Final = 16 * 1024 * 1024
MAX_SHOPIFY_SCAN_BYTES: Final = 256 * 1024 * 1024
MAX_SHOPIFY_SCAN_SECONDS: Final = 600.0
MAX_SHOPIFY_RESPONSE_SECONDS: Final = 30
SHOPIFY_PAGE_DELAY_SECONDS: Final = 1.0
# Shopify serves its oldest supported version once this one is retired.
SHOPIFY_API_VERSION: Final = "2026-10"
# More variants per page would pass the API's query cost limit.
SHOPIFY_VARIANTS_PER_PRODUCT: Final = 100
SHOPIFY_CDN_HOST: Final = "cdn.shopify.com"


@dataclass(frozen=True, slots=True)
class ShopifyStore:
    """One validated HTTPS storefront origin, optionally limited to a collection."""

    origin: str
    hostname: str
    collection: str | None = None
