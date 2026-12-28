from urllib.parse import parse_qs, urlsplit

import pytest

from rss2discord.providers.woocommerce import http as woocommerce_http
from rss2discord.providers.woocommerce.catalog import WooCommerceCatalogClient
from rss2discord.providers.woocommerce.models import WooCommerceProduct
from rss2discord.transports import FeedFetchError
from tests.woocommerce_helpers import (
    CATEGORY_URL,
    SHOP_URL,
    RecordingGet,
    StubResponse,
    categories_payload,
    category_payload,
    no_wait_fetch_retry_policy,
    product_payload,
    products_payload,
)


def test_catalog_enforces_the_wall_clock_limit(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    times = iter((0.0, 301.0))
    monkeypatch.setattr(
        "rss2discord.providers.woocommerce.catalog.time.monotonic",
        lambda: next(times),
    )

    with pytest.raises(FeedFetchError) as error:
        WooCommerceCatalogClient().fetch_catalog(
            SHOP_URL,
            retry_policy=no_wait_fetch_retry_policy(),
            is_shutdown_requested=lambda: False,
        )

    assert error.value.cause_type == "ScanTimeLimitExceeded"


def catalog(
    monkeypatch: pytest.MonkeyPatch,
    responses: list[StubResponse],
) -> tuple[tuple[WooCommerceProduct, ...], RecordingGet]:
    get = RecordingGet(responses)
    monkeypatch.setattr(woocommerce_http.requests, "get", get)
    products = WooCommerceCatalogClient().fetch_catalog(
        SHOP_URL,
        retry_policy=no_wait_fetch_retry_policy(),
        is_shutdown_requested=lambda: False,
    )
    return products, get


def _page(
    product_ids: list[int],
    *,
    total: int,
    pages: int,
) -> StubResponse:
    return StubResponse(
        products_payload([product_payload(product_id) for product_id in product_ids]),
        headers={"X-WP-Total": str(total), "X-WP-TotalPages": str(pages)},
    )


def test_woocommerce_catalog_paginates_until_total(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    products, get = catalog(
        monkeypatch,
        [
            _page(list(range(1, 101)), total=101, pages=2),
            _page([101], total=101, pages=2),
        ],
    )

    assert [product.id for product in products] == list(range(1, 102))
    queries = [parse_qs(urlsplit(url).query) for url in get.urls]
    assert [query["page"] for query in queries] == [["1"], ["2"]]
    assert all(query["per_page"] == ["100"] for query in queries)


def test_woocommerce_catalog_accepts_empty_shop(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    products, _get = catalog(
        monkeypatch,
        [
            StubResponse(
                products_payload([]),
                headers={"X-WP-Total": "0", "X-WP-TotalPages": "0"},
            ),
        ],
    )

    assert products == ()


def test_woocommerce_catalog_rejects_incomplete_page(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    response = _page([1], total=2, pages=1)
    with pytest.raises(FeedFetchError, match="IncompleteCatalog"):
        catalog(monkeypatch, [response, response, response])


def _page_with_malformed(
    count: int,
    malformed: int,
    *,
    total: int,
    pages: int,
    first_id: int = 1,
) -> StubResponse:
    payloads = [product_payload(first_id + index) for index in range(count)]
    for payload in payloads[:malformed]:
        payload["prices"] = None
    return StubResponse(
        products_payload(payloads),
        headers={"X-WP-Total": str(total), "X-WP-TotalPages": str(pages)},
    )


def test_woocommerce_catalog_skips_a_few_malformed_products(
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    products, _get = catalog(
        monkeypatch,
        [
            _page_with_malformed(100, 1, total=102, pages=2),
            _page_with_malformed(2, 1, total=102, pages=2, first_id=101),
        ],
    )

    assert [product.id for product in products] == [*range(2, 101), 102]
    assert "Skipped malformed product 1 (invalid: prices)" in caplog.text
    assert "Skipped malformed product 101 (invalid: prices)" in caplog.text


@pytest.mark.parametrize(("count", "malformed"), [(1, 1), (10, 2), (100, 11)])
def test_woocommerce_catalog_rejects_a_page_with_many_malformed_products(
    monkeypatch: pytest.MonkeyPatch,
    count: int,
    malformed: int,
) -> None:
    page = _page_with_malformed(count, malformed, total=count, pages=1)
    with pytest.raises(FeedFetchError, match="InvalidResponse"):
        catalog(monkeypatch, [page])


@pytest.mark.parametrize("content", [b"{}", b"not json", b"[null]"])
def test_woocommerce_catalog_rejects_a_response_without_products(
    monkeypatch: pytest.MonkeyPatch,
    content: bytes,
) -> None:
    page = StubResponse(
        content,
        headers={"X-WP-Total": "1", "X-WP-TotalPages": "1"},
    )
    with pytest.raises(FeedFetchError, match="InvalidResponse"):
        catalog(monkeypatch, [page])


def test_woocommerce_discovery_skips_a_malformed_product(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    get = RecordingGet([_page_with_malformed(3, 1, total=3, pages=1)])
    monkeypatch.setattr(woocommerce_http.requests, "get", get)

    products = WooCommerceCatalogClient().fetch_latest_products(SHOP_URL)

    assert [item.product.id for item in products] == [3, 2]


def test_woocommerce_catalog_rejects_duplicate_product_ids(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    pages = [
        _page(list(range(1, 101)), total=101, pages=2),
        _page([1], total=101, pages=2),
    ]
    with pytest.raises(FeedFetchError, match="DuplicateProductId"):
        catalog(monkeypatch, pages)


def test_woocommerce_catalog_rejects_pagination_drift(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    first = _page(list(range(1, 101)), total=101, pages=2)
    second = _page([101], total=102, pages=2)
    with pytest.raises(FeedFetchError, match="PaginationDrift"):
        catalog(monkeypatch, [first, second] * 3)


def test_woocommerce_catalog_rejects_product_limit(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    response = StubResponse(
        products_payload([]),
        headers={"X-WP-Total": "5001", "X-WP-TotalPages": "51"},
    )
    with pytest.raises(FeedFetchError, match="ProductLimitExceeded"):
        catalog(monkeypatch, [response])


def test_woocommerce_catalog_rejects_page_limit(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    response = StubResponse(
        products_payload([]),
        headers={"X-WP-Total": "100", "X-WP-TotalPages": "51"},
    )
    with pytest.raises(FeedFetchError, match="PageLimitExceeded"):
        catalog(monkeypatch, [response])


def test_woocommerce_catalog_finds_a_category_despite_shifting_pages(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Given - the shop reports one page, and a category repeats on the second
    first_page = [
        category_payload(number, f"Category {number}", f"category-{number}")
        for number in range(1, 101)
    ]
    second_page = [first_page[-1], category_payload(200, "SSD/HDD", "ssd-hdd")]
    headers = {"X-WP-TotalPages": "1"}
    get = RecordingGet(
        [
            StubResponse(categories_payload(first_page), headers=headers),
            StubResponse(categories_payload(second_page), headers=headers),
            _page([1], total=1, pages=1),
        ],
    )
    monkeypatch.setattr(woocommerce_http.requests, "get", get)

    # When
    products = WooCommerceCatalogClient().fetch_catalog(
        CATEGORY_URL,
        retry_policy=no_wait_fetch_retry_policy(),
        is_shutdown_requested=lambda: False,
    )

    # Then
    assert [product.id for product in products] == [1]


def test_woocommerce_catalog_rejects_unknown_category(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    get = RecordingGet(
        [
            StubResponse(
                categories_payload(
                    [category_payload(100, "SSD/HDD", "ssd-hdd")],
                ),
            ),
        ],
    )
    monkeypatch.setattr(woocommerce_http.requests, "get", get)

    with pytest.raises(FeedFetchError, match="UnknownCategory"):
        WooCommerceCatalogClient().fetch_catalog(
            CATEGORY_URL.replace("ssd-hdd", "missing"),
            retry_policy=no_wait_fetch_retry_policy(),
            is_shutdown_requested=lambda: False,
        )
