import json
from collections.abc import Callable, Iterator, Mapping
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import TracebackType
from typing import Self
from urllib.parse import parse_qs, urlsplit

import pytest
import requests

from rss2discord.configuration import FeedConfig
from rss2discord.delivery_store import DeliveryStore
from rss2discord.discord.client import DiscordDeliveryResult
from rss2discord.fetch_errors import FeedFetchError
from rss2discord.models import PriceDirection
from rss2discord.providers.shopify import catalog as shopify_catalog
from rss2discord.providers.shopify.bounds import ShopifyStore
from rss2discord.providers.shopify.catalog import (
    ShopifyCatalogClient,
    normalize_store_url,
)
from rss2discord.providers.shopify.models import (
    RawShopifyProduct,
    ShopifyProduct,
    build_product,
    first_party_image_url,
)
from rss2discord.providers.shopify.prices import ShopifyCatalog, ShopifyPriceMonitor
from rss2discord.providers.shopify.strategy import ShopifyStrategy
from rss2discord.retries import (
    FeedFetchInterruptedError,
    FetchRetryPolicy,
    SQLiteRetryPolicy,
)
from rss2discord.transports.paced_scan import PacedScan
from rss2discord.transports.price_monitor import (
    PriceAlertDelivery,
    PriceMonitorDependencies,
)
from tests.setec_price_monitor_helpers import RecordingSender

ROOT = "https://shop.example/"
STORE = ShopifyStore("https://shop.example", "shop.example")
IMAGE = "https://cdn.shopify.com/s/files/1/0591/files/phone.jpg?v=1"
RECENTLY = (datetime.now(UTC) - timedelta(hours=1)).isoformat()
type Json = dict[str, object]


def variant(
    variant_id: int,
    price: str,
    *,
    title: str = "Default Title",
    compare_at: str | None = None,
    available: bool = True,
    sku: str | None = "SKU1",
) -> Json:
    return {
        "id": f"gid://shopify/ProductVariant/{variant_id}",
        "title": title,
        "price": {"amount": price},
        "compareAtPrice": None if compare_at is None else {"amount": compare_at},
        "availableForSale": available,
        "sku": sku,
    }


def raw_product(
    product_id: int,
    *variants: Json,
    handle: str | None = None,
    published_at: str = RECENTLY,
) -> Json:
    return {
        "id": f"gid://shopify/Product/{product_id}",
        "title": f"Product {product_id}",
        "handle": handle or f"product-{product_id}",
        "publishedAt": published_at,
        "vendor": "Apple",
        "productType": "iPhone",
        "variants": {
            "nodes": list(variants) or [variant(product_id * 10, "1000.0")],
        },
        "images": {"nodes": [{"url": IMAGE}]},
    }


def page(*items: Json, after: str | None = None, currency: str = "MKD") -> Json:
    """One store page; ``after`` is the cursor of the next page."""
    return {
        "data": {
            "shop": {"paymentSettings": {"currencyCode": currency}},
            "products": {
                "pageInfo": {"hasNextPage": after is not None, "endCursor": after},
                "nodes": list(items),
            },
        },
    }


def serve(
    monkeypatch: pytest.MonkeyPatch,
    *answers: Json | FeedFetchError,
) -> list[Json]:
    """Answer requests in order; record the query variables of each."""
    requested: list[Json] = []
    remaining = list(answers)

    def request(_scan: object, url: str, *, timeout: float) -> bytes:
        del timeout
        parsed = urlsplit(url)
        assert parsed.hostname == "shop.example"
        assert parsed.path == "/api/2026-10/graphql.json"
        requested.append(json.loads(parse_qs(parsed.query)["variables"][0]))
        answer = remaining.pop(0)
        if isinstance(answer, FeedFetchError):
            raise answer
        return json.dumps(answer).encode()

    monkeypatch.setattr(PacedScan, "_request", request)
    return requested


def throttle(retry_after: float | None) -> FeedFetchError:
    return FeedFetchError(
        "Shopify",
        "HTTPError",
        status_code=429,
        retryable=True,
        retry_after=retry_after,
    )


def client(sleeps: list[float] | None = None) -> ShopifyCatalogClient:
    recorded = sleeps if sleeps is not None else []
    return ShopifyCatalogClient(sleep=recorded.append)


def build(raw: Json) -> ShopifyProduct:
    product = build_product(RawShopifyProduct.model_validate(raw), STORE, "MKD")
    assert product is not None
    return product


@pytest.mark.parametrize(
    ("url", "collection"),
    [
        ("https://shop.example", None),
        ("https://shop.example/", None),
        ("https://shop.example/collections/iphone-17/", "iphone-17"),
    ],
)
def test_shopify_accepts_store_roots_and_collections(
    url: str,
    collection: str | None,
) -> None:
    store = normalize_store_url(url)

    assert store.origin == "https://shop.example"
    assert store.collection == collection


@pytest.mark.parametrize(
    "url",
    [
        "http://shop.example/",
        "https://shop.example/?page=2",
        "https://shop.example/#top",
        "https://shop.example:8443/",
        "https://user:pass@shop.example/",
        "https://localhost/",
        "https://127.0.0.1/",
        "https://shop.example/products/phone",
        "https://shop.example/collections/Phones",
        "https://shop.example/collections/a/b",
        "https://shop.example/collections/..",
    ],
)
def test_shopify_rejects_other_urls(url: str) -> None:
    with pytest.raises(FeedFetchError, match="InvalidUrl"):
        normalize_store_url(url)


def test_shopify_scans_every_page_and_pauses_between_them(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    requested = serve(
        monkeypatch,
        page(raw_product(1), raw_product(2), after="next"),
        page(raw_product(3)),
    )
    sleeps: list[float] = []

    catalog = client(sleeps).fetch_catalog(
        ROOT,
        retry_policy=FetchRetryPolicy(sleep=lambda _: True, on_retry=lambda *_: None),
        is_shutdown_requested=lambda: False,
    )

    assert [product.product_id for product in catalog] == ["1", "2", "3"]
    assert {product.currency for product in catalog} == {"MKD"}
    assert requested == [
        {"first": 250, "after": None, "variants": 100},
        {"first": 250, "after": "next", "variants": 100},
    ]
    assert sleeps == [1.0]


def test_shopify_reads_one_collection(monkeypatch: pytest.MonkeyPatch) -> None:
    listing = page(raw_product(1))
    data = listing["data"]
    assert isinstance(data, dict)
    data["collection"] = {"products": data.pop("products")}
    missing = page()
    missing_data = missing["data"]
    assert isinstance(missing_data, dict)
    missing_data["collection"] = None
    requested = serve(monkeypatch, listing, missing)
    url = f"{ROOT}collections/iphone-17"

    assert len(client().fetch_latest_products(url)) == 1
    assert requested[0]["handle"] == "iphone-17"

    # A deleted collection must not look like an empty shop.
    catalog_client = client()
    with pytest.raises(FeedFetchError, match="InvalidResponse"):
        catalog_client.fetch_latest_products(url)


def test_shopify_skips_only_the_unusable_products(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    missing_variants = raw_product(2)
    missing_variants["variants"] = {"nodes": []}
    serve(
        monkeypatch,
        page(
            raw_product(1),
            missing_variants,
            raw_product(3, handle="bad/handle"),
            raw_product(4, variant(40, "12,00")),
            raw_product(5),
        ),
    )

    catalog = client().fetch_latest_products(ROOT)

    assert [product.product_id for product in catalog] == ["1", "5"]


def test_shopify_retries_a_catalog_that_shifts_during_the_scan(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    serve(monkeypatch, page(raw_product(2), after="next"), page(raw_product(2)))

    catalog_client = client()

    with pytest.raises(FeedFetchError, match="CatalogChanged") as error:
        catalog_client.fetch_latest_products(ROOT)

    assert error.value.retryable


@pytest.mark.parametrize(
    ("answer", "cause", "retryable"),
    [
        ({}, "InvalidResponse", False),
        (page(currency="mkd"), "InvalidResponse", False),
        (
            {"errors": [{"message": "m", "extensions": {"code": "THROTTLED"}}]},
            "Throttled",
            True,
        ),
        ({"errors": [{"message": "Unknown field"}]}, "QueryRejected", False),
    ],
)
def test_shopify_rejects_unusable_responses(
    monkeypatch: pytest.MonkeyPatch,
    answer: Json,
    cause: str,
    retryable: bool,
) -> None:
    serve(monkeypatch, answer)

    catalog_client = client()

    with pytest.raises(FeedFetchError, match=cause) as error:
        catalog_client.fetch_latest_products(ROOT)

    assert error.value.retryable is retryable


def test_shopify_rejects_a_catalog_above_the_page_limit(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(shopify_catalog, "MAX_SHOPIFY_PAGES", 2)
    serve(
        monkeypatch,
        page(raw_product(1), after="a"),
        page(raw_product(2), after="b"),
    )

    catalog_client = client()

    with pytest.raises(FeedFetchError, match="PageLimitExceeded"):
        catalog_client.fetch_latest_products(ROOT)


class FakeResponse:
    def __init__(self, status_code: int, headers: Mapping[str, str]) -> None:
        self.status_code = status_code
        self.headers = dict(headers)

    def __enter__(self) -> Self:
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        pass

    def raise_for_status(self) -> None:
        if self.status_code >= 400:
            raise requests.HTTPError

    def iter_content(self, chunk_size: int) -> Iterator[bytes]:
        del chunk_size
        yield b"{}"


@pytest.mark.parametrize(
    ("status", "headers", "cause", "retryable"),
    [
        (301, {"Location": "https://evil.example/"}, "InvalidRedirect", False),
        (429, {"Retry-After": "7"}, "HTTP 429", True),
        (403, {}, "HTTP 403", False),
    ],
)
def test_shopify_refuses_redirects_and_retries_only_transient_errors(
    monkeypatch: pytest.MonkeyPatch,
    status: int,
    headers: Mapping[str, str],
    cause: str,
    retryable: bool,
) -> None:
    def get(*_args: object, **_kwargs: object) -> FakeResponse:
        return FakeResponse(status, headers)

    monkeypatch.setattr(requests, "get", get)

    catalog_client = client()

    with pytest.raises(FeedFetchError, match=cause) as error:
        catalog_client.fetch_latest_products(ROOT)

    assert error.value.retryable is retryable


@pytest.mark.parametrize(
    ("url", "expected"),
    [
        (IMAGE, True),
        ("https://shop.example/cdn/shop/files/phone.jpg", True),
        ("https://other.example/cdn/shop/files/phone.jpg", False),
        ("https://cdn.shopify.com/other/phone.jpg", False),
        ("http://cdn.shopify.com/s/files/phone.jpg", False),
        ("https://cdn.shopify.com/s/files/../x.jpg", False),
    ],
)
def test_shopify_keeps_only_first_party_images(url: str, expected: bool) -> None:
    assert (first_party_image_url(url, "shop.example") is not None) is expected


def test_shopify_discovery_lists_priced_products_oldest_first(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    serve(
        monkeypatch,
        page(
            raw_product(1, published_at="2026-12-10T10:00:00+01:00"),
            raw_product(2, variant(20, "0.0")),
            raw_product(3, published_at="2026-12-01T10:00:00+01:00"),
        ),
    )

    entries, label = ShopifyStrategy().fetch_entries(ROOT)

    assert [entry.product_id for entry in entries] == ["3", "1"]
    assert label == "Shopify"


def test_shopify_card_shows_the_lowest_variant_price_and_its_discount() -> None:
    product = build(
        raw_product(
            7,
            variant(71, "64990.00", title="256GB", compare_at="69990.00"),
            variant(72, "79990.00", title="512GB", available=False),
        ),
    )

    data = ShopifyStrategy().get_entry_data(product)

    assert data.link == "https://shop.example/products/product-7"
    assert data.image_url == IMAGE
    assert data.categories == ("iPhone",)
    assert data.discount_percentage == "7.1%"
    assert [(metric.label, metric.value) for metric in data.source_metrics] == [
        ("From", "64.990 ден."),
        ("Original", "69.990 ден."),
        ("Stock", "In stock"),
        ("Brand", "Apple"),
    ]


class CatalogStub:
    def __init__(self, batches: list[tuple[ShopifyProduct, ...]]) -> None:
        self._batches = batches

    def fetch_catalog(
        self,
        url: str,
        *,
        retry_policy: FetchRetryPolicy,
        is_shutdown_requested: Callable[[], bool],
    ) -> tuple[ShopifyProduct, ...]:
        del url, retry_policy, is_shutdown_requested
        return self._batches.pop(0)


def test_shopify_price_monitor_alerts_each_variant_separately(
    tmp_path: Path,
) -> None:
    def phone(large_price: str) -> ShopifyProduct:
        return build(
            raw_product(
                7,
                variant(71, "64990.00", title="256GB"),
                variant(72, large_price, title="512GB"),
            ),
        )

    sender = RecordingSender([DiscordDeliveryResult.DELIVERED])
    feed = FeedConfig(
        id="istyle-products",
        url=ROOT,
        webhook="https://discord.example.test/webhooks/id/token",
        strategy="shopify",
    )
    dependencies = PriceMonitorDependencies[ShopifyCatalog](
        catalog=CatalogStub([(phone("79990.00"),), (phone("74990.00"),)]),
        snapshots=None,  # type: ignore[arg-type]
        sender=sender,
        fetch_retry_policy=FetchRetryPolicy(
            sleep=lambda _: True,
            on_retry=lambda *_: None,
        ),
        sqlite_retry_policy=SQLiteRetryPolicy(
            sleep=lambda _: True,
            on_retry=lambda *_: None,
        ),
        delivery=PriceAlertDelivery(
            sleep=lambda _: True,
            delay_between_posts=0,
            is_shutdown_requested=lambda: False,
        ),
    )

    with DeliveryStore(tmp_path / "state.db") as store:
        monitor = ShopifyPriceMonitor(feed, replace(dependencies, snapshots=store))
        monitor.scan()
        monitor.scan()

        assert len(sender.messages) == 1
        entry = sender.messages[0].entry
        assert entry.title == "Product 7 - 512GB"
        assert entry.link == "https://shop.example/products/product-7?variant=72"
        assert entry.price_direction is PriceDirection.DECREASE
        assert [(metric.label, metric.value) for metric in entry.source_metrics] == [
            ("Price", "74.990 ден."),
            ("Previous", "79.990 ден."),
            ("Stock", "In stock"),
            ("Brand", "Apple"),
        ]
        snapshots = store.load_price_snapshots("istyle-products")
        assert sorted(snapshot.product_id for snapshot in snapshots) == ["71", "72"]
        assert all(snapshot.available for snapshot in snapshots)


def test_shopify_waits_out_a_throttled_page_and_resumes_it(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    requested = serve(
        monkeypatch,
        page(raw_product(1), after="next"),
        throttle(5),
        page(raw_product(2)),
    )
    sleeps: list[float] = []

    catalog = client(sleeps).fetch_latest_products(ROOT)

    assert [product.product_id for product in catalog] == ["1", "2"]
    assert [request["after"] for request in requested] == [None, "next", "next"]
    assert sum(sleeps) == 1.0 + 5.0


@pytest.mark.parametrize("retry_after", [None, 600.0])
def test_shopify_gives_up_on_a_throttle_without_a_short_retry_after(
    monkeypatch: pytest.MonkeyPatch,
    retry_after: float | None,
) -> None:
    serve(monkeypatch, throttle(retry_after))
    sleeps: list[float] = []

    catalog_client = client(sleeps)

    with pytest.raises(FeedFetchError, match="HTTP 429"):
        catalog_client.fetch_latest_products(ROOT)

    assert sleeps == []


def test_shopify_stops_waiting_when_shutdown_is_requested(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    serve(monkeypatch, page(raw_product(1), after="next"))
    sleeps: list[float] = []

    catalog_client = client(sleeps)

    with pytest.raises(FeedFetchInterruptedError):
        catalog_client.fetch_latest_products(
            ROOT,
            is_shutdown_requested=lambda: bool(sleeps),
        )

    assert sleeps == [1.0]
