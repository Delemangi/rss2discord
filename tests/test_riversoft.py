import json
from collections.abc import Callable, Mapping
from dataclasses import replace
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path

import pytest
from bs4 import BeautifulSoup

from rss2discord.configuration import FeedConfig
from rss2discord.delivery_store import DeliveryStore
from rss2discord.discord.client import DiscordDeliveryResult
from rss2discord.fetch_errors import FeedFetchError
from rss2discord.models import PriceDirection
from rss2discord.providers.riversoft import catalog as riversoft_catalog
from rss2discord.providers.riversoft.catalog import RiverSoftCatalogClient
from rss2discord.providers.riversoft.models import RiverSoftProduct
from rss2discord.providers.riversoft.parser import (
    parse_product_tile,
    parse_total_products,
    validate_category_url,
)
from rss2discord.providers.riversoft.prices import (
    RiverSoftCatalog,
    RiverSoftPriceMonitor,
)
from rss2discord.providers.riversoft.strategy import RiverSoftStrategy
from rss2discord.retries import FetchRetryPolicy, SQLiteRetryPolicy
from rss2discord.transports import paced_scan
from rss2discord.transports.price_monitor import (
    PriceAlertDelivery,
    PriceMonitorDependencies,
)
from tests.setec_price_monitor_helpers import RecordingSender

ROOT = (
    "https://riversoft.mk/product-category/mobilni-tableti-chasovnici/mobilni-telefoni/"
)
NOW = datetime(2026, 12, 20, tzinfo=UTC)


def tile(
    number: int,
    *,
    slug: str | None = None,
    name: str | None = None,
    price: str = "110.990",
    was: str | None = None,
    stock: str | None = "На залиха",
    image: str | None = None,
) -> str:
    slug = slug or f"mobile-model-{number}"
    name = f"Mobile Model {number}" if name is None else name
    image = image or f"/media/riversoft/{number}.webp"
    was_html = f'<span class="was">{was}</span>' if was is not None else ""
    sale = " price--sale" if was is not None else ""
    stock_html = f'<div class="tile__stock">{stock}</div>' if stock is not None else ""
    return f"""
    <article class="tile">
      <div class="tile__img"><a href="/product/{slug}/"><img src="{image}"></a></div>
      <div class="tile__body">
        <a class="tile__name" href="/product/{slug}/">{name}</a>
        <div class="tile__prices"><span class="price{sale}">{price}<small>ден</small></span>{was_html}</div>
        {stock_html}
      </div>
    </article>"""


def page(total: int | None, *tiles: str) -> str:
    item_list = (
        '<script type="application/ld+json">'
        + json.dumps({"@type": "ItemList", "numberOfItems": total})
        + "</script>"
        if total is not None
        else ""
    )
    return f"<html><head>{item_list}</head><body>{''.join(tiles)}</body></html>"


def tiles(start: int, count: int) -> list[str]:
    return [tile(number) for number in range(start, start + count)]


def serve(monkeypatch: pytest.MonkeyPatch, pages: Mapping[str, str]) -> list[str]:
    requested: list[str] = []

    def fetch(_scan: object, url: str) -> bytes:
        requested.append(url)
        return pages[url.removeprefix(ROOT)].encode()

    monkeypatch.setattr(paced_scan.PacedScan, "fetch", fetch)
    return requested


def client() -> RiverSoftCatalogClient:
    return RiverSoftCatalogClient(sleep=lambda _: None)


def retry_policy() -> FetchRetryPolicy:
    return FetchRetryPolicy(sleep=lambda _: True, on_retry=lambda *_: None)


def parse(html: str) -> RiverSoftProduct | None:
    item = BeautifulSoup(html, "html.parser").select("article.tile")[0]
    return parse_product_tile(item, observed_at=NOW)


@pytest.mark.parametrize(
    "url",
    [
        ROOT,
        ROOT.removesuffix("/"),
        "https://www.riversoft.mk/product-category/kompjuteri-i-oprema/",
    ],
)
def test_riversoft_canonicalizes_category_urls(url: str) -> None:
    assert validate_category_url(url).startswith(
        "https://riversoft.mk/product-category/",
    )
    assert validate_category_url(url).endswith("/")


@pytest.mark.parametrize(
    "url",
    [
        "http://riversoft.mk/product-category/tv-audio/",
        "https://riversoft.mk/product-category/",
        "https://riversoft.mk/product-category/tv-audio/?page=2",
        "https://riversoft.mk/product-category/tv-audio/#x",
        "https://riversoft.mk/product-category/../admin/",
        "https://riversoft.mk/product-category/TV-Audio/",
        "https://riversoft.mk/product-category/tv%2Daudio/",
        "https://riversoft.mk/product/some-phone-1/",
        "https://riversoft.mk:8443/product-category/tv-audio/",
        "https://evil.example/product-category/tv-audio/",
    ],
)
def test_riversoft_rejects_other_urls(url: str) -> None:
    with pytest.raises(FeedFetchError, match="InvalidUrl"):
        validate_category_url(url)


def test_riversoft_parses_a_discounted_tile() -> None:
    product = parse(
        tile(5, slug="toner-hp-ce255a-6k-100025-1", price="5.980", was="6.990"),
    )

    assert product is not None
    assert product.product_id == "toner-hp-ce255a-6k-100025-1"
    assert product.url == "https://riversoft.mk/product/toner-hp-ce255a-6k-100025-1/"
    assert product.image_url == "https://riversoft.mk/media/riversoft/5.webp"
    assert product.price == Decimal(5980)
    assert product.original_price == Decimal(6990)
    assert product.available is True


@pytest.mark.parametrize(
    ("stock", "available"),
    [
        ("На залиха", True),
        ("Нема на залиха", False),
        ("По нарачка", None),
        (None, None),
    ],
)
def test_riversoft_reports_stock_only_when_the_label_is_clear(
    stock: str | None,
    available: bool | None,
) -> None:
    product = parse(tile(1, stock=stock))

    assert product is not None
    assert product.available is available


def test_riversoft_drops_an_original_price_that_is_not_higher() -> None:
    product = parse(tile(1, price="7.990", was="7.990"))

    assert product is not None
    assert product.original_price is None


@pytest.mark.parametrize("price", ["", "0", "Повикајте", "<!-- 100 -->"])
def test_riversoft_skips_a_tile_without_a_usable_price(price: str) -> None:
    assert parse(tile(1, price=price)) is None


@pytest.mark.parametrize(
    "html",
    [
        tile(1, name=""),
        tile(1, slug="Bad_Slug"),
        tile(1).replace("/product/", "/other/"),
    ],
)
def test_riversoft_rejects_a_tile_without_identity(html: str) -> None:
    item = BeautifulSoup(html, "html.parser").select("article.tile")[0]

    with pytest.raises(FeedFetchError, match="InvalidProduct"):
        parse_product_tile(item, observed_at=NOW)


@pytest.mark.parametrize(
    "image",
    [
        "https://evil.example/x.webp",
        "//evil.example/x.webp",
        "/media/../admin",
        "/static/x.webp",
    ],
)
def test_riversoft_keeps_only_first_party_media_images(image: str) -> None:
    product = parse(tile(1, image=image))

    assert product is not None
    assert product.image_url is None


def test_riversoft_requires_a_valid_item_count() -> None:
    document = BeautifulSoup(page(None), "html.parser")
    invalid = BeautifulSoup(page(-1), "html.parser")

    assert parse_total_products(document) is None
    with pytest.raises(FeedFetchError, match="InvalidPaginator"):
        parse_total_products(invalid)


def test_riversoft_scans_every_page_in_a_stable_order(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    requested = serve(
        monkeypatch,
        {
            "?sort=name": page(61, *tiles(1, 60)),
            "?sort=name&page=2": page(61, tile(61)),
        },
    )

    products = client().fetch_catalog(
        ROOT,
        retry_policy=retry_policy(),
        is_shutdown_requested=lambda: False,
    )

    assert len(products) == 61
    assert requested == [f"{ROOT}?sort=name", f"{ROOT}?sort=name&page=2"]


def test_riversoft_discovery_reads_only_the_newest_page_oldest_first(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    requested = serve(monkeypatch, {"?sort=new": page(733, *tiles(1, 60))})

    entries, label = RiverSoftStrategy().fetch_entries(ROOT)

    assert label == "RiverSoft"
    assert requested == [f"{ROOT}?sort=new"]
    assert entries[0].product_id == "mobile-model-60"
    assert entries[-1].product_id == "mobile-model-1"


@pytest.mark.parametrize(
    ("second_page", "cause"),
    [
        (page(62, tile(61)), "CatalogChanged"),
        (page(61), "IncompleteCatalog"),
        (page(61, tile(60)), "CatalogChanged"),
    ],
)
def test_riversoft_retries_a_category_that_changes_during_the_scan(
    monkeypatch: pytest.MonkeyPatch,
    second_page: str,
    cause: str,
) -> None:
    serve(
        monkeypatch,
        {"?sort=name": page(61, *tiles(1, 60)), "?sort=name&page=2": second_page},
    )
    catalog_client = client()

    with pytest.raises(FeedFetchError, match=cause) as error:
        catalog_client.fetch_catalog(
            ROOT,
            retry_policy=FetchRetryPolicy(
                sleep=lambda _: True,
                on_retry=lambda *_: None,
            ),
            is_shutdown_requested=lambda: False,
        )

    assert error.value.retryable


@pytest.mark.parametrize(
    ("document", "cause"),
    [
        (page(None), "NotAListing"),
        (page(riversoft_catalog.MAX_RIVERSOFT_PRODUCTS + 1), "ProductLimitExceeded"),
    ],
)
def test_riversoft_rejects_pages_that_are_not_bounded_listings(
    monkeypatch: pytest.MonkeyPatch,
    document: str,
    cause: str,
) -> None:
    serve(monkeypatch, {"?sort=new": document})
    catalog_client = client()

    with pytest.raises(FeedFetchError, match=cause):
        catalog_client.fetch_latest_products(ROOT)


def test_riversoft_card_shows_price_original_stock_and_discount() -> None:
    product = parse(tile(1, price="5.980", was="6.990"))
    assert product is not None

    data = RiverSoftStrategy().get_entry_data(product)

    assert data.discount_percentage == "14.4%"
    assert [(metric.label, metric.value) for metric in data.source_metrics] == [
        ("Price", "5.980 ден."),
        ("Original", "6.990 ден."),
        ("Stock", "In stock"),
    ]


class CatalogStub:
    def __init__(self, batches: list[tuple[RiverSoftProduct, ...]]) -> None:
        self._batches = batches

    def fetch_catalog(
        self,
        url: str,
        *,
        retry_policy: FetchRetryPolicy,
        is_shutdown_requested: Callable[[], bool],
    ) -> tuple[RiverSoftProduct, ...]:
        del url, retry_policy, is_shutdown_requested
        return self._batches.pop(0)


def test_riversoft_price_monitor_baselines_then_alerts_a_drop(tmp_path: Path) -> None:
    def product(price: str) -> RiverSoftProduct:
        parsed = parse(tile(1, price=price))
        assert parsed is not None
        return parsed

    sender = RecordingSender([DiscordDeliveryResult.DELIVERED])
    feed = FeedConfig(
        id="riversoft-phones",
        url=ROOT,
        webhook="https://discord.example.test/webhooks/id/token",
        strategy="riversoft",
    )
    dependencies = PriceMonitorDependencies[RiverSoftCatalog](
        catalog=CatalogStub([(product("110.990"),), (product("99.990"),)]),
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
        monitor = RiverSoftPriceMonitor(feed, replace(dependencies, snapshots=store))
        monitor.scan()
        monitor.scan()

        assert len(sender.messages) == 1
        entry = sender.messages[0].entry
        assert entry.price_direction is PriceDirection.DECREASE
        assert [(metric.label, metric.value) for metric in entry.source_metrics] == [
            ("Price", "99.990 ден."),
            ("Previous", "110.990 ден."),
            ("Stock", "In stock"),
        ]
        snapshots = store.load_price_snapshots("riversoft-phones")
        assert snapshots[0].available is True
