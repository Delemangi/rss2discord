"""Bounded complete-catalog traversal of a public Shopify storefront."""

import json
import logging
import re
import time
from collections.abc import Callable
from ipaddress import ip_address
from typing import Final
from urllib.parse import urlencode, urlsplit, urlunsplit

import requests
from pydantic import ValidationError

from rss2discord.providers.catalog_dedupe import append_unique_products
from rss2discord.providers.shopify.bounds import (
    MAX_SHOPIFY_PAGES,
    MAX_SHOPIFY_RESPONSE_BYTES,
    MAX_SHOPIFY_RESPONSE_SECONDS,
    MAX_SHOPIFY_SCAN_BYTES,
    MAX_SHOPIFY_SCAN_SECONDS,
    MAX_SHOPIFY_THROTTLE_DELAY_SECONDS,
    MAX_SHOPIFY_THROTTLE_RETRIES,
    MAX_SHOPIFY_VARIANTS,
    SHOPIFY_LABEL,
    SHOPIFY_PAGE_DELAY_SECONDS,
    SHOPIFY_PAGE_SIZE,
    SHOPIFY_STREAM_CHUNK_BYTES,
    SHOPIFY_USER_AGENT,
    ShopifyStore,
)
from rss2discord.providers.shopify.models import (
    RawShopifyProduct,
    ShopifyProduct,
    build_product,
)
from rss2discord.retries import (
    FeedFetchInterruptedError,
    FetchRetryPolicy,
    parse_retry_after,
)
from rss2discord.transports.base import FeedFetchError
from rss2discord.transports.bounded_http import read_bounded_content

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
        """Return the catalog oldest-published first for discovery."""
        products = self._scan_catalog(
            normalize_store_url(url),
            is_shutdown_requested,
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
        return retry_policy.execute(
            lambda: self._scan_catalog(store, is_shutdown_requested),
        )

    def _scan_catalog(
        self,
        store: ShopifyStore,
        is_shutdown_requested: Callable[[], bool],
    ) -> tuple[ShopifyProduct, ...]:
        scan = _Scan(store, is_shutdown_requested, self._sleep)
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
            if len(raw_products) < SHOPIFY_PAGE_SIZE:
                if skipped:
                    logger.warning(
                        "Shopify store %s: skipped %d malformed products",
                        store.hostname,
                        skipped,
                    )
                return tuple(products)
        raise FeedFetchError(SHOPIFY_LABEL, "PageLimitExceeded")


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


class _Scan:
    """One bounded scan: shared deadline, byte budget and shutdown checks."""

    def __init__(
        self,
        store: ShopifyStore,
        is_shutdown_requested: Callable[[], bool],
        sleep: Callable[[float], None],
    ) -> None:
        self._store = store
        self._is_shutdown_requested = is_shutdown_requested
        self._sleep = sleep
        self._deadline = time.monotonic() + MAX_SHOPIFY_SCAN_SECONDS
        self._remaining_bytes = MAX_SHOPIFY_SCAN_BYTES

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
        for attempt in range(MAX_SHOPIFY_THROTTLE_RETRIES + 1):
            try:
                content = self._request(url, timeout=self._request_timeout())
                break
            except FeedFetchError as error:
                delay = self._throttle_delay(error, attempt)
                if delay is None:
                    raise
                self.pause(delay)
        else:  # pragma: no cover - the loop always breaks or raises
            raise AssertionError
        try:
            return json.loads(content)
        except ValueError:
            raise FeedFetchError(SHOPIFY_LABEL, "InvalidResponse") from None

    def _throttle_delay(self, error: FeedFetchError, attempt: int) -> float | None:
        """Return how long to wait before retrying a throttled page, if at all."""
        delay = error.retry_after
        if error.status_code != 429 or attempt == MAX_SHOPIFY_THROTTLE_RETRIES:
            return None
        if delay is None or delay > MAX_SHOPIFY_THROTTLE_DELAY_SECONDS:
            return None
        return delay if time.monotonic() + delay < self._deadline else None

    def pause(self, seconds: float) -> None:
        """Wait in short steps so a shutdown never waits out a long delay."""
        remaining = seconds
        while remaining > 0:
            if self._is_shutdown_requested():
                raise FeedFetchInterruptedError
            step = min(1.0, remaining)
            self._sleep(step)
            remaining -= step

    def _request_timeout(self) -> float:
        if self._is_shutdown_requested():
            raise FeedFetchInterruptedError
        remaining_seconds = self._deadline - time.monotonic()
        if remaining_seconds <= 0:
            raise FeedFetchError(SHOPIFY_LABEL, "ScanTimeLimitExceeded")
        return min(MAX_SHOPIFY_RESPONSE_SECONDS, remaining_seconds)

    def _request(self, url: str, *, timeout: float) -> bytes:
        try:
            with requests.get(
                url,
                headers={
                    "Accept": "application/json",
                    "User-Agent": SHOPIFY_USER_AGENT,
                },
                timeout=timeout,
                stream=True,
                allow_redirects=False,
            ) as response:
                if 300 <= response.status_code < 400:
                    raise FeedFetchError(SHOPIFY_LABEL, "InvalidRedirect")
                _check_response_status(response)
                content = read_bounded_content(
                    response,
                    label=SHOPIFY_LABEL,
                    max_bytes=MAX_SHOPIFY_RESPONSE_BYTES,
                    chunk_bytes=SHOPIFY_STREAM_CHUNK_BYTES,
                    remaining_bytes=self._remaining_bytes,
                )
        except (
            requests.ConnectionError,
            requests.Timeout,
            requests.exceptions.ChunkedEncodingError,
        ) as error:
            raise FeedFetchError(
                SHOPIFY_LABEL,
                type(error).__name__,
                retryable=True,
            ) from None
        except requests.RequestException as error:
            raise FeedFetchError(SHOPIFY_LABEL, type(error).__name__) from None
        self._remaining_bytes -= len(content)
        return content


def _check_response_status(response: requests.Response) -> None:
    try:
        response.raise_for_status()
    except requests.HTTPError:
        status = response.status_code
        raise FeedFetchError(
            SHOPIFY_LABEL,
            "HTTPError",
            status_code=status,
            retryable=status in {408, 429} or 500 <= status < 600,
            retry_after=parse_retry_after(response.headers.get("Retry-After")),
        ) from None


def _is_forbidden_hostname(hostname: str) -> bool:
    lowered = hostname.lower()
    if lowered == "localhost" or lowered.endswith(".localhost"):
        return True
    try:
        ip_address(lowered)
    except ValueError:
        return False
    return True
