import json
from collections.abc import Callable, Mapping
from dataclasses import replace
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path

import pytest
from bs4 import BeautifulSoup

from rss2discord.app import RSSToDiscord
from rss2discord.configuration import AppConfig, FeedConfig
from rss2discord.delivery_store import DeliveryStore
from rss2discord.discord.client import DiscordDeliveryResult
from rss2discord.fetch_errors import FeedFetchError
from rss2discord.models import PriceDirection
from rss2discord.providers.loging.catalog import LogingCatalogClient
from rss2discord.providers.loging.models import LogingProduct, RawLogingProduct
from rss2discord.providers.loging.parser import (
    build_product,
    parse_listing,
    validate_category_url,
)
from rss2discord.providers.loging.prices import LogingCatalog, LogingPriceMonitor
from rss2discord.providers.loging.strategy import LogingStrategy
from rss2discord.retries import FetchRetryPolicy, SQLiteRetryPolicy
from rss2discord.transports import paced_scan
from rss2discord.transports.price_monitor import (
    PriceAlertDelivery,
    PriceMonitorDependencies,
)
from tests.app_helpers import FakeSender
from tests.setec_price_monitor_helpers import RecordingSender

ROOT = "https://www.loging.mk/2149/BrowseProducts"
NOW = datetime(2026, 12, 21, tzinfo=UTC)
JsonObject = dict[str, object]


def product(number: int, **overrides: object) -> JsonObject:
    values: JsonObject = {
        "id": number,
        "title": f"Полнач {number}",
        "code": f"NE-{number}",
        "imageUrl": f"/Files/Write/Images/Products/max/{number}_jpg_max.webp?v=1",
        "url": f"/2176/{number}/0/ShowProduct/Polnach_{number}",
        "price": 1540,
        "isForSale": True,
        "stock": "in-stock",
        "dataComplete": True,
    }
    values.update(overrides)
    return values


def page(
    products: list[JsonObject],
    *,
    total: int,
    number: int = 1,
    category_id: int = 2149,
    size: int = 12,
) -> str:
    key = {
        "variant": "category",
        "categoryId": category_id,
        "size": size,
        "page": number,
    }
    state = {
        "seed.browseListing": {
            "key": json.dumps(key),
            "listing": {
                "products": products,
                "total": total,
                "page": number,
                "size": size,
                "sort": "title",
                "dir": "asc",
                "category": {"id": category_id, "name": "Додатоци"},
            },
        },
    }
    return (
        '<html><body><script id="ng-state" type="application/json">'
        f"{json.dumps(state)}</script></body></html>"
    )


def products(start: int, count: int) -> list[JsonObject]:
    return [product(number) for number in range(start, start + count)]


def serve(monkeypatch: pytest.MonkeyPatch, pages: Mapping[str, str]) -> list[str]:
    requested: list[str] = []

    def fetch(_scan: object, url: str) -> bytes:
        requested.append(url)
        return pages[url.removeprefix(ROOT)].encode()

    monkeypatch.setattr(paced_scan.PacedScan, "fetch", fetch)
    return requested


def client() -> LogingCatalogClient:
    return LogingCatalogClient(sleep=lambda _: None)


def retry_policy() -> FetchRetryPolicy:
    return FetchRetryPolicy(sleep=lambda _: True, on_retry=lambda *_: None)


def build(**overrides: object) -> LogingProduct | None:
    return build_product(
        RawLogingProduct.model_validate(product(206469, **overrides)),
        observed_at=NOW,
    )


@pytest.mark.parametrize(
    "url",
    [ROOT, f"{ROOT}/", "https://loging.mk/2149/BrowseProducts"],
)
def test_loging_canonicalizes_category_urls(url: str) -> None:
    assert validate_category_url(url) == (ROOT, 2149)


@pytest.mark.parametrize(
    "url",
    [
        "http://www.loging.mk/2149/BrowseProducts",
        "https://www.loging.mk/2149/BrowseProducts?sort=date",
        "https://www.loging.mk/-1/BrowseProducts/mn",
        "https://www.loging.mk/api/StorefrontSearch/browse",
        "https://www.loging.mk/2176/206469/0/ShowProduct/Polnach",
        "https://www.loging.mk:8443/2149/BrowseProducts",
        "https://evil.example/2149/BrowseProducts",
    ],
)
def test_loging_rejects_other_urls(url: str) -> None:
    with pytest.raises(FeedFetchError, match="InvalidUrl"):
        validate_category_url(url)


def test_loging_builds_a_product_from_the_embedded_listing() -> None:
    item = build()

    assert item is not None
    assert item.product_id == "206469"
    assert item.name == "Полнач 206469"
    assert item.url == "https://www.loging.mk/2176/206469/0/ShowProduct/Polnach_206469"
    assert item.image_url == (
        "https://www.loging.mk/Files/Write/Images/Products/max/206469_jpg_max.webp?v=1"
    )
    assert item.price == Decimal(1540)
    assert item.available is True
    assert item.sku == "NE-206469"


@pytest.mark.parametrize(
    ("stock", "available"),
    [("in-stock", True), ("expected", False), ("discontinued", None), (None, None)],
)
def test_loging_maps_stock_states(stock: str | None, available: bool | None) -> None:
    item = build(stock=stock)

    assert item is not None
    assert item.available is available


@pytest.mark.parametrize(
    "overrides",
    [{"isForSale": False}, {"price": None}, {"price": 0}],
)
def test_loging_skips_a_product_that_is_not_for_sale(overrides: JsonObject) -> None:
    assert build(**overrides) is None


@pytest.mark.parametrize(
    "url",
    ["https://evil.example/x", "/2176/1/0/ShowProduct/../admin", "/Admin/1"],
)
def test_loging_rejects_a_product_with_an_unexpected_url(url: str) -> None:
    with pytest.raises(FeedFetchError, match="InvalidProduct"):
        build(url=url)


@pytest.mark.parametrize(
    "image",
    [
        "https://evil.example/a.webp",
        "/Files/Private/a.pdf",
        "/Files/Write/Images/Products/../x",
    ],
)
def test_loging_keeps_only_product_images(image: str) -> None:
    item = build(imageUrl=image)

    assert item is not None
    assert item.image_url is None


@pytest.mark.parametrize(
    ("html", "cause"),
    [
        ("<html></html>", "NotAListing"),
        (
            '<script id="ng-state" type="application/json">{}</script>',
            "InvalidResponse",
        ),
        (page([], total=0, category_id=1), "NotAListing"),
        (page([], total=0, size=500), "InvalidPaginator"),
    ],
)
def test_loging_rejects_pages_without_this_category_listing(
    html: str,
    cause: str,
) -> None:
    document = BeautifulSoup(html, "html.parser")

    with pytest.raises(FeedFetchError, match=cause):
        parse_listing(document, category_id=2149)


def test_loging_scans_every_page_in_title_order(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    requested = serve(
        monkeypatch,
        {
            "?sort=title&dir=asc": page(products(1, 12), total=13),
            "?sort=title&dir=asc&page=2": page(products(13, 1), total=13, number=2),
        },
    )

    items = client().fetch_catalog(
        ROOT,
        retry_policy=retry_policy(),
        is_shutdown_requested=lambda: False,
    )

    assert [item.product_id for item in items] == [str(n) for n in range(1, 14)]
    assert requested == [
        f"{ROOT}?sort=title&dir=asc",
        f"{ROOT}?sort=title&dir=asc&page=2",
    ]


def test_loging_discovery_reads_the_newest_page_oldest_first(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    serve(monkeypatch, {"?sort=date&dir=desc": page(products(1, 12), total=306)})

    entries, label = LogingStrategy().fetch_entries(ROOT)

    assert label == "Loging"
    assert entries[0].product_id == "12"
    assert entries[-1].product_id == "1"


def test_loging_posts_the_first_product_for_sale_in_a_category_without_prices(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    unpriced = product(1, price=None, isForSale=False)
    newest = {"?sort=date&dir=desc": page([unpriced], total=1)}
    serve(monkeypatch, newest)
    feed = FeedConfig(
        id="loging-robots",
        strategy="loging",
        url=ROOT,
        webhook="https://discord.example.test/hook",
    )
    sender = FakeSender([True])

    with DeliveryStore(tmp_path / "state.db") as store:
        app = RSSToDiscord(
            AppConfig(feeds=(feed,), delay_between_posts=0),
            store,
            sender,
        )
        app.process_feed(feed)
        newest["?sort=date&dir=desc"] = page([product(2), unpriced], total=2)
        app.process_feed(feed)
        app.process_feed(feed)

    assert [message.entry.title for message in sender.messages] == ["Полнач 2"]


@pytest.mark.parametrize(
    ("second_page", "cause"),
    [
        (page(products(13, 1), total=14, number=2), "CatalogChanged"),
        (page([], total=13, number=2), "IncompleteCatalog"),
        (page(products(12, 1), total=13, number=2), "CatalogChanged"),
    ],
)
def test_loging_retries_a_category_that_changes_during_the_scan(
    monkeypatch: pytest.MonkeyPatch,
    second_page: str,
    cause: str,
) -> None:
    serve(
        monkeypatch,
        {
            "?sort=title&dir=asc": page(products(1, 12), total=13),
            "?sort=title&dir=asc&page=2": second_page,
        },
    )
    catalog_client = client()
    policy = retry_policy()

    with pytest.raises(FeedFetchError, match=cause) as error:
        catalog_client.fetch_catalog(
            ROOT,
            retry_policy=policy,
            is_shutdown_requested=lambda: False,
        )

    assert error.value.retryable


def test_loging_rejects_a_category_above_the_product_limit(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    serve(monkeypatch, {"?sort=date&dir=desc": page(products(1, 12), total=3001)})
    catalog_client = client()

    with pytest.raises(FeedFetchError, match="ProductLimitExceeded"):
        catalog_client.fetch_latest_products(ROOT)


def test_loging_card_shows_price_stock_and_code() -> None:
    item = build(stock="expected")
    assert item is not None

    data = LogingStrategy().get_entry_data(item)

    assert [(metric.label, metric.value) for metric in data.source_metrics] == [
        ("Price", "1.540 ден."),
        ("Stock", "On order"),
        ("SKU", "NE-206469"),
    ]


class CatalogStub:
    def __init__(self, batches: list[tuple[LogingProduct, ...]]) -> None:
        self._batches = batches

    def fetch_catalog(
        self,
        url: str,
        *,
        retry_policy: FetchRetryPolicy,
        is_shutdown_requested: Callable[[], bool],
    ) -> tuple[LogingProduct, ...]:
        del url, retry_policy, is_shutdown_requested
        return self._batches.pop(0)


def test_loging_price_monitor_baselines_then_alerts_a_drop(tmp_path: Path) -> None:
    first, second = build(price=1540), build(price=1290)
    assert first is not None
    assert second is not None
    sender = RecordingSender([DiscordDeliveryResult.DELIVERED])
    feed = FeedConfig(
        id="loging-accessories",
        url=ROOT,
        webhook="https://discord.example.test/webhooks/id/token",
        strategy="loging",
    )
    dependencies = PriceMonitorDependencies[LogingCatalog](
        catalog=CatalogStub([(first,), (second,)]),
        snapshots=None,  # type: ignore[arg-type]
        sender=sender,
        fetch_retry_policy=retry_policy(),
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
        monitor = LogingPriceMonitor(feed, replace(dependencies, snapshots=store))
        monitor.scan()
        monitor.scan()

        assert len(sender.messages) == 1
        entry = sender.messages[0].entry
        assert entry.price_direction is PriceDirection.DECREASE
        assert [(metric.label, metric.value) for metric in entry.source_metrics][
            :2
        ] == [
            ("Price", "1.290 ден."),
            ("Previous", "1.540 ден."),
        ]


def test_catalog_skips_a_malformed_product(monkeypatch: pytest.MonkeyPatch) -> None:
    listing = page([product(1, title=""), *products(2, 2)], total=3)
    serve(
        monkeypatch,
        {"?sort=title&dir=asc": listing},
    )

    found = client().fetch_catalog(
        ROOT,
        retry_policy=retry_policy(),
        is_shutdown_requested=lambda: False,
    )

    assert [item.product_id for item in found] == ["2", "3"]
