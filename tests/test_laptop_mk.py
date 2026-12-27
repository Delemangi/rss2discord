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
from rss2discord.providers.laptop_mk.catalog import LaptopMkCatalogClient
from rss2discord.providers.laptop_mk.models import LaptopMkProduct
from rss2discord.providers.laptop_mk.parser import (
    parse_product_card,
    parse_total_products,
    validate_category_url,
)
from rss2discord.providers.laptop_mk.prices import (
    LaptopMkCatalog,
    LaptopMkPriceMonitor,
)
from rss2discord.providers.laptop_mk.strategy import LaptopMkStrategy
from rss2discord.retries import FetchRetryPolicy, SQLiteRetryPolicy
from rss2discord.transports import paced_scan
from rss2discord.transports.price_monitor import (
    PriceAlertDelivery,
    PriceMonitorDependencies,
)
from tests.setec_price_monitor_helpers import RecordingSender

ROOT = "https://laptop.mk/laptops"
IMAGE = "https://laptop.mk/image/cache/catalog/2026/a-200x160h.Jpeg"
PLACEHOLDER = "data:image/png;base64,iVBORw0KGgo="
NOW = datetime(2026, 12, 21, tzinfo=UTC)


def card(
    product_id: int,
    *,
    name: str | None = None,
    price: str = "26,886 ден.",
    old: str | None = None,
    out_of_stock: bool = False,
    lazy: bool = True,
    href: str | None = None,
) -> str:
    name = f"Laptop {product_id}" if name is None else name
    href = href or f"https://laptop.mk/laptops/laptop-{product_id}?limit=100"
    image = (
        f'<img class="img-responsive img-first lazyload" src="{PLACEHOLDER}" data-src="{IMAGE}">'
        if lazy
        else f'<img class="img-responsive img-first" src="{IMAGE}">'
    )
    prices = (
        f'<span class="price-new">{price}</span> <span class="price-old">{old}</span>'
        if old is not None
        else f'<span class="price-normal">{price}</span>'
    )
    layout = "product-layout out-of-stock" if out_of_stock else "product-layout"
    return f"""
    <div class="{layout}"><div class="product-thumb">
      <div class="image"><a href="{href}">{image}</a></div>
      <div class="caption">
        <div class="stats">
          <span class="stat-1"><span class="stats-label">Бренд:</span> <span>Lenovo</span></span>
          <span class="stat-2"><span class="stats-label">Шифра:</span> <span>46525{product_id}</span></span>
        </div>
        <div class="name"><a href="{href}">{name}</a></div>
        <div class="price"><div>{prices}</div></div>
        <button onclick="cart.add('{product_id}', '1');">Купи</button>
      </div>
    </div></div>"""


def page(total: int | None, *cards: str) -> str:
    summary = (
        f'<div class="col-sm-6 text-right">од 1 до {len(cards)} | вкупно: {total} '
        "производи (1 Страници)</div>"
        if total is not None
        else ""
    )
    return f"<html><body>{''.join(cards)}{summary}</body></html>"


def serve(monkeypatch: pytest.MonkeyPatch, pages: Mapping[str, str]) -> list[str]:
    requested: list[str] = []

    def fetch(_scan: object, url: str) -> bytes:
        requested.append(url)
        # The live site carries stray invalid UTF-8 bytes.
        return pages[url.removeprefix(ROOT)].encode() + b"\xff"

    monkeypatch.setattr(paced_scan.PacedScan, "fetch", fetch)
    return requested


def client() -> LaptopMkCatalogClient:
    return LaptopMkCatalogClient(sleep=lambda _: None)


def retry_policy() -> FetchRetryPolicy:
    return FetchRetryPolicy(sleep=lambda _: True, on_retry=lambda *_: None)


def parse(html: str) -> LaptopMkProduct | None:
    item = BeautifulSoup(html, "html.parser").select("div.product-layout")[0]
    return parse_product_card(item, observed_at=NOW)


@pytest.mark.parametrize(
    "url",
    [
        "https://laptop.mk/laptops",
        "https://laptop.mk/laptops/",
        "https://www.laptop.mk/laptops",
    ],
)
def test_laptop_mk_canonicalizes_category_urls(url: str) -> None:
    assert validate_category_url(url) == ROOT


@pytest.mark.parametrize(
    "url",
    [
        "http://laptop.mk/laptops",
        "https://laptop.mk/",
        "https://laptop.mk/laptops?limit=100",
        "https://laptop.mk/laptops#top",
        "https://laptop.mk/laptops/some-product",
        "https://laptop.mk:8443/laptops",
        "https://user@laptop.mk/laptops",
        "https://evil.example/laptops",
    ],
)
def test_laptop_mk_rejects_other_urls(url: str) -> None:
    with pytest.raises(FeedFetchError, match="InvalidUrl"):
        validate_category_url(url)


def test_laptop_mk_parses_a_discounted_lazy_loaded_card() -> None:
    product = parse(card(12426, price="38,086 ден.", old="39,990 ден."))

    assert product is not None
    assert product.product_id == "12426"
    assert product.url == "https://laptop.mk/laptops/laptop-12426"
    assert product.image_url == IMAGE
    assert product.price == Decimal(38086)
    assert product.original_price == Decimal(39990)
    assert product.available is True
    assert product.brand == "Lenovo"
    assert product.sku == "4652512426"


def test_laptop_mk_reads_an_eager_image_and_out_of_stock_class() -> None:
    product = parse(card(1, lazy=False, out_of_stock=True))

    assert product is not None
    assert product.image_url == IMAGE
    assert product.available is False


@pytest.mark.parametrize("price", ["", "Повикај", "26.886,00 EUR"])
def test_laptop_mk_skips_a_card_without_a_usable_price(price: str) -> None:
    assert parse(card(1, price=price)) is None


@pytest.mark.parametrize(
    "html",
    [
        card(1, name=""),
        card(1, href="https://evil.example/laptops/a"),
        card(1, href="https://laptop.mk/laptops/../admin"),
        card(1).replace("cart.add", "wishlist.add"),
    ],
)
def test_laptop_mk_rejects_a_card_without_identity(html: str) -> None:
    item = BeautifulSoup(html, "html.parser").select("div.product-layout")[0]

    with pytest.raises(FeedFetchError, match="InvalidProduct"):
        parse_product_card(item, observed_at=NOW)


def test_laptop_mk_drops_an_image_from_another_host() -> None:
    product = parse(card(1).replace(IMAGE, "https://evil.example/image/a.jpg"))

    assert product is not None
    assert product.image_url is None


def test_laptop_mk_reads_the_total_from_the_pagination_summary() -> None:
    assert parse_total_products(BeautifulSoup(page(391, card(1)), "html.parser")) == 391
    assert (
        parse_total_products(BeautifulSoup(page(None, card(1)), "html.parser")) is None
    )


def test_laptop_mk_reads_a_whole_category_in_one_request(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    requested = serve(
        monkeypatch,
        {"?limit=1000&sort=pd.name&order=ASC": page(3, card(1), card(2), card(3))},
    )

    products = client().fetch_catalog(
        ROOT,
        retry_policy=retry_policy(),
        is_shutdown_requested=lambda: False,
    )

    assert [product.product_id for product in products] == ["1", "2", "3"]
    assert requested == [f"{ROOT}?limit=1000&sort=pd.name&order=ASC"]


def test_laptop_mk_discovery_reads_the_newest_products_oldest_first(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    serve(
        monkeypatch,
        {
            "?limit=100&sort=p.date_added&order=DESC": page(
                391,
                *(card(n) for n in range(1, 101)),
            ),
        },
    )

    entries, label = LaptopMkStrategy().fetch_entries(ROOT)

    assert label == "Laptop.mk"
    assert entries[0].product_id == "100"
    assert entries[-1].product_id == "1"


COMPUTER_MK_ROOT = "https://computer.mk/Video_Cards"


def computer_mk_page(total: int, *product_ids: int) -> str:
    return page(
        total,
        *(
            card(number, href=f"{COMPUTER_MK_ROOT}/gpu-{number}?fq=1")
            for number in product_ids
        ),
    )


def serve_computer_mk(
    monkeypatch: pytest.MonkeyPatch,
    *documents: str,
) -> list[str]:
    requested: list[str] = []

    def fetch(_scan: object, url: str) -> bytes:
        requested.append(url)
        return documents[len(requested) - 1].encode()

    monkeypatch.setattr(paced_scan.PacedScan, "fetch", fetch)
    return requested


def test_computer_mk_reads_every_page_in_stock_without_forbidden_parameters(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    requested = serve_computer_mk(
        monkeypatch,
        computer_mk_page(3, 1, 2),
        computer_mk_page(3, 3),
    )

    products = client().fetch_latest_products(COMPUTER_MK_ROOT)

    assert [product.product_id for product in products] == ["1", "2", "3"]
    assert products[0].url == "https://computer.mk/Video_Cards/gpu-1"
    assert requested == [f"{COMPUTER_MK_ROOT}?fq=1&page={n}" for n in (1, 2)]


def test_computer_mk_price_scan_reads_the_products_in_stock(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    serve_computer_mk(monkeypatch, computer_mk_page(1, 7))

    products = client().fetch_catalog(
        COMPUTER_MK_ROOT,
        retry_policy=retry_policy(),
        is_shutdown_requested=lambda: False,
    )

    assert [product.product_id for product in products] == ["7"]


def test_computer_mk_rejects_a_catalog_that_ends_early(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    serve_computer_mk(monkeypatch, computer_mk_page(3, 1, 2), computer_mk_page(3))
    catalog_client = client()

    with pytest.raises(FeedFetchError, match="IncompleteCatalog"):
        catalog_client.fetch_latest_products(COMPUTER_MK_ROOT)


@pytest.mark.parametrize(
    ("document", "cause", "retryable"),
    [
        (page(None, card(1)), "NotAListing", False),
        (page(1001, card(1)), "ProductLimitExceeded", False),
        (page(3, card(1), card(2)), "IncompleteCatalog", True),
        (page(2, card(1), card(1)), "DuplicateProductId", False),
    ],
)
def test_laptop_mk_rejects_an_incomplete_or_unbounded_category(
    monkeypatch: pytest.MonkeyPatch,
    document: str,
    cause: str,
    retryable: bool,
) -> None:
    serve(monkeypatch, {"?limit=1000&sort=pd.name&order=ASC": document})
    catalog_client = client()
    policy = retry_policy()

    with pytest.raises(FeedFetchError, match=cause) as error:
        catalog_client.fetch_catalog(
            ROOT,
            retry_policy=policy,
            is_shutdown_requested=lambda: False,
        )

    assert error.value.retryable is retryable


def test_laptop_mk_card_shows_price_original_stock_brand_and_sku() -> None:
    product = parse(card(5, price="38,086 ден.", old="39,990 ден."))
    assert product is not None

    data = LaptopMkStrategy().get_entry_data(product)

    assert data.discount_percentage == "4.8%"
    assert [(metric.label, metric.value) for metric in data.source_metrics] == [
        ("Price", "38.086 ден."),
        ("Original", "39.990 ден."),
        ("Stock", "In stock"),
        ("Brand", "Lenovo"),
        ("SKU", "465255"),
    ]


class CatalogStub:
    def __init__(self, batches: list[tuple[LaptopMkProduct, ...]]) -> None:
        self._batches = batches

    def fetch_catalog(
        self,
        url: str,
        *,
        retry_policy: FetchRetryPolicy,
        is_shutdown_requested: Callable[[], bool],
    ) -> tuple[LaptopMkProduct, ...]:
        del url, retry_policy, is_shutdown_requested
        return self._batches.pop(0)


def test_laptop_mk_price_monitor_baselines_then_alerts_a_drop(tmp_path: Path) -> None:
    def product(price: str) -> LaptopMkProduct:
        parsed = parse(card(1, price=price))
        assert parsed is not None
        return parsed

    sender = RecordingSender([DiscordDeliveryResult.DELIVERED])
    feed = FeedConfig(
        id="laptop-mk-laptops",
        url=ROOT,
        webhook="https://discord.example.test/webhooks/id/token",
        strategy="laptop_mk",
    )
    dependencies = PriceMonitorDependencies[LaptopMkCatalog](
        catalog=CatalogStub([(product("26,886 ден."),), (product("24,990 ден."),)]),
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
        monitor = LaptopMkPriceMonitor(feed, replace(dependencies, snapshots=store))
        monitor.scan()
        monitor.scan()

        assert len(sender.messages) == 1
        entry = sender.messages[0].entry
        assert entry.price_direction is PriceDirection.DECREASE
        assert [(metric.label, metric.value) for metric in entry.source_metrics][
            :2
        ] == [
            ("Price", "24.990 ден."),
            ("Previous", "26.886 ден."),
        ]
        assert store.load_price_snapshots("laptop-mk-laptops")[0].available is True
