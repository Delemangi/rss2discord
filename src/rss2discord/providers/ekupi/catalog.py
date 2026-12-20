"""Bounded, sequential server-rendered eKupi category scraping."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from datetime import UTC, datetime
from math import ceil
from typing import Any, Final, Protocol

from bs4 import BeautifulSoup
from curl_cffi import requests as curl_requests

from rss2discord.fetch_errors import FeedFetchError
from rss2discord.providers.ekupi.bounds import (
    EKUPI_LABEL,
    EKUPI_PAGE_SIZE,
    EKUPI_USER_AGENT,
    MAX_EKUPI_PRODUCTS,
    MAX_EKUPI_REQUESTS,
    MAX_EKUPI_RESPONSE_BYTES,
    MAX_EKUPI_SCAN_BYTES,
    MAX_EKUPI_SCAN_SECONDS,
)
from rss2discord.providers.ekupi.models import EkupiProduct
from rss2discord.providers.ekupi.parser import (
    HTML_PARSER,
    parse_products,
    parse_total_products,
    validate_ekupi_url,
)
from rss2discord.retries import (
    FeedFetchInterruptedError,
    FetchRetryPolicy,
    parse_retry_after,
)
from rss2discord.transports.bounded_http import validate_content_length
from rss2discord.transports.catalog_http import BoundedContentCallback
from rss2discord.transports.scan_budget import ScanBudget, ScanLimits

__all__ = ["EkupiCatalogClient"]

EKUPI_SCAN_LIMITS: Final = ScanLimits(
    label=EKUPI_LABEL,
    max_seconds=MAX_EKUPI_SCAN_SECONDS,
    max_requests=MAX_EKUPI_REQUESTS,
    max_bytes=MAX_EKUPI_SCAN_BYTES,
)


class _HttpResponse(Protocol):
    status_code: int
    headers: Mapping[str, str]
    encoding: str | None

    def raise_for_status(self) -> None: ...


def _perform_request(
    url: str,
    *,
    headers: Mapping[str, str],
    timeout: float,
    content_callback: Callable[[bytes], int],
) -> Any:  # noqa: ANN401
    return curl_requests.get(
        url,
        headers=headers,
        timeout=timeout,
        allow_redirects=False,
        stream=False,
        content_callback=content_callback,
    )


class EkupiCatalogClient:
    """Fetch the complete configured category listing within fixed scan bounds."""

    def fetch_latest_products(
        self,
        url: str,
        is_shutdown_requested: Callable[[], bool] = lambda: False,
    ) -> tuple[EkupiProduct, ...]:
        # The listing has no newest-first order that robots.txt allows, so
        # discovery compares the complete category with what was seen before.
        return self.fetch_catalog(url, is_shutdown_requested=is_shutdown_requested)

    def fetch_catalog(
        self,
        url: str,
        *,
        retry_policy: FetchRetryPolicy | None = None,
        is_shutdown_requested: Callable[[], bool] = lambda: False,
    ) -> tuple[EkupiProduct, ...]:
        root = validate_ekupi_url(url)
        budget = ScanBudget.start(EKUPI_SCAN_LIMITS, is_shutdown_requested)

        def operation() -> tuple[EkupiProduct, ...]:
            return self._scan_catalog(root, budget)

        if retry_policy is not None:
            return retry_policy.execute(
                operation,
                retry_guard=budget.require_retry_delay,
            )
        return operation()

    def _scan_catalog(
        self,
        root: str,
        budget: ScanBudget,
    ) -> tuple[EkupiProduct, ...]:
        first = BeautifulSoup(self._fetch_html(root, budget), HTML_PARSER)
        total = parse_total_products(first)
        if total is None:
            # Top-level eKupi categories are landing pages without a listing.
            raise FeedFetchError(EKUPI_LABEL, "NotAListing")
        if total > MAX_EKUPI_PRODUCTS:
            raise FeedFetchError(EKUPI_LABEL, "ProductLimitExceeded")
        page_count = ceil(total / EKUPI_PAGE_SIZE)
        observed_at = datetime.now(UTC)
        products: list[EkupiProduct] = []
        seen: set[str] = set()
        for page in range(1, page_count + 1):
            document = (
                first
                if page == 1
                else BeautifulSoup(
                    self._fetch_html(f"{root}?page={page}", budget),
                    HTML_PARSER,
                )
            )
            if parse_total_products(document) != total:
                raise FeedFetchError(EKUPI_LABEL, "CatalogChanged", retryable=True)
            card_count, page_products = parse_products(
                document,
                observed_at=observed_at,
            )
            expected = min(EKUPI_PAGE_SIZE, total - (page - 1) * EKUPI_PAGE_SIZE)
            if card_count != expected:
                raise FeedFetchError(
                    EKUPI_LABEL,
                    "IncompleteCatalog",
                    retryable=True,
                )
            for product in page_products:
                if product.product_id in seen:
                    # The listing shifted between pages during the scan.
                    raise FeedFetchError(
                        EKUPI_LABEL,
                        "CatalogChanged",
                        retryable=True,
                    )
                seen.add(product.product_id)
                products.append(product)
        return tuple(products)

    @staticmethod
    def _fetch_html(url: str, budget: ScanBudget) -> str:
        budget.before_request()
        state = BoundedContentCallback.start(
            budget,
            max_bytes=MAX_EKUPI_RESPONSE_BYTES,
            label=EKUPI_LABEL,
        )
        try:
            response = _perform_request(
                url,
                headers={"Accept": "text/html", "User-Agent": EKUPI_USER_AGENT},
                timeout=budget.request_timeout(),
                content_callback=state.write,
            )
        except FeedFetchError, FeedFetchInterruptedError:
            raise
        except (curl_requests.exceptions.RequestException, ValueError) as error:
            if state.abort_error is not None:
                raise state.abort_error from None
            raise FeedFetchError(
                EKUPI_LABEL,
                type(error).__name__,
                retryable=True,
            ) from None
        if state.abort_error is not None:
            raise state.abort_error
        budget.after_request()
        return _decode_html(response, state.content)


def _decode_html(response: _HttpResponse, content: bytearray) -> str:
    if 300 <= response.status_code < 400:
        raise FeedFetchError(EKUPI_LABEL, "InvalidRedirect")
    try:
        response.raise_for_status()
    except curl_requests.exceptions.HTTPError:
        status = response.status_code
        raise FeedFetchError(
            EKUPI_LABEL,
            "HTTPError",
            status_code=status,
            retryable=status == 429 or 500 <= status < 600,
            retry_after=parse_retry_after(response.headers.get("Retry-After")),
        ) from None
    validate_content_length(
        response,
        label=EKUPI_LABEL,
        max_bytes=MAX_EKUPI_RESPONSE_BYTES,
        invalid_cause="ResponseTooLarge",
    )
    try:
        return bytes(content).decode(response.encoding or "utf-8", errors="strict")
    except UnicodeDecodeError:
        raise FeedFetchError(EKUPI_LABEL, "InvalidResponse") from None
