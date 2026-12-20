"""Immutable request and response limits for Shopify storefront scans."""

from dataclasses import dataclass
from typing import Final

SHOPIFY_LABEL: Final = "Shopify"
SHOPIFY_PAGE_SIZE: Final = 250
MAX_SHOPIFY_PAGES: Final = 40
MAX_SHOPIFY_PRODUCTS: Final = SHOPIFY_PAGE_SIZE * MAX_SHOPIFY_PAGES
MAX_SHOPIFY_VARIANTS: Final = 20_000
MAX_SHOPIFY_VARIANTS_PER_PRODUCT: Final = 2_048
MAX_SHOPIFY_RESPONSE_BYTES: Final = 16 * 1024 * 1024
MAX_SHOPIFY_SCAN_BYTES: Final = 256 * 1024 * 1024
MAX_SHOPIFY_SCAN_SECONDS: Final = 600.0
MAX_SHOPIFY_RESPONSE_SECONDS: Final = 30
SHOPIFY_STREAM_CHUNK_BYTES: Final = 64 * 1024
# Shopify throttles bursts of storefront JSON requests with HTTP 429.
SHOPIFY_PAGE_DELAY_SECONDS: Final = 3.0
# A throttled page is retried in place, so the scan never restarts from page
# one while the store is still asking it to slow down.
MAX_SHOPIFY_THROTTLE_RETRIES: Final = 2
MAX_SHOPIFY_THROTTLE_DELAY_SECONDS: Final = 120.0
SHOPIFY_USER_AGENT: Final = (
    "rss2discord/0.1 (+https://github.com/Delemangi/rss2discord)"
)
SHOPIFY_CDN_HOST: Final = "cdn.shopify.com"


@dataclass(frozen=True, slots=True)
class ShopifyStore:
    """One validated HTTPS storefront origin and its products endpoint."""

    origin: str
    hostname: str
    products_path: str
