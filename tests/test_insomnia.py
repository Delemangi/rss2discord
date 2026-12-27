"""Insomnia category parsing, discovery and price monitoring."""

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
from rss2discord.providers.insomnia.catalog import InsomniaCatalogClient
from rss2discord.providers.insomnia.models import InsomniaProduct
from rss2discord.providers.insomnia.parser import (
    parse_product_card,
    validate_category_url,
)
from rss2discord.providers.insomnia.prices import (
    InsomniaCatalog,
    InsomniaPriceMonitor,
)
from rss2discord.providers.insomnia.strategy import InsomniaStrategy
from rss2discord.retries import FetchRetryPolicy, SQLiteRetryPolicy
from rss2discord.transports import paced_scan
from rss2discord.transports.price_monitor import (
    PriceAlertDelivery,
    PriceMonitorDependencies,
)
from tests.fakes import RecordingSender

ROOT = "https://insomnia.mk/catalog/outletpolovni-gaming-kompjuteri"
IMAGE = "https://insomnia.mk/files/resized/products/pc.500x500.png"
THEME_IMAGE = "https://insomnia.mk/design/theme/images/no-bg.png"
IN_STOCK = ("in", "На залиха - Магацин")


def card(
    product_id: int = 1,
    *,
    name: str = "Insomnia OUTLET 01",
    price: str = "43 000",
    old: str | None = None,
    stock: tuple[str, str] = IN_STOCK,
    href: str = "/products/insomnia-outlet-01",
) -> str:
    kind, label = stock
    old_price = (
        f'<span class="app-price app-price--old"><span class="fn_old_price">{old}'
        "</span> ден.</span>"
        if old is not None
        else ""
    )
    return f"""
    <div class="col-6 fn_product">
      <a class="product product__link" href="{href}" data-product="{product_id}">
        <div class="product__image">
          <img src="{THEME_IMAGE}"><img data-src="{IMAGE}">
          <span class="product__label product__label--sale">-7%</span>
          <span class="product__label product__label--stock product__label--{kind}">
            {label}</span>
        </div>
        <div class="product__name">{name}</div>
        <ul>
          <li class="product__features__item"><span>CPU:</span>
            <span>AMD Ryzen 5 5600</span></li>
          <li class="product__features__item"><span>RAM:</span>
            <span>16GB DDR4-3200</span></li>
        </ul>
        {old_price}
        <span class="app-price"><span class="fn_price">{price}</span> ден.</span>
      </a>
    </div>"""


def page(total: int | None, *cards: str) -> str:
    count = (
        f'<span class="fn_products_total_num">{total}</span>'
        if total is not None
        else ""
    )
    return f'{count}<div id="fn_products_content">{"".join(cards)}</div>'


def serve(monkeypatch: pytest.MonkeyPatch, document: str) -> list[str]:
    requested: list[str] = []

    def fetch(_scan: object, url: str) -> bytes:
        requested.append(url)
        return document.encode()

    monkeypatch.setattr(paced_scan.PacedScan, "fetch", fetch)
    return requested


def retry_policy() -> FetchRetryPolicy:
    return FetchRetryPolicy(sleep=lambda _: True, on_retry=lambda *_: None)


def parse(html: str) -> InsomniaProduct | None:
    item = BeautifulSoup(html, "html.parser").select(".fn_product")[0]
    return parse_product_card(item, observed_at=datetime(2026, 12, 27, tzinfo=UTC))


def product(html: str) -> InsomniaProduct:
    parsed = parse(html)
    assert parsed is not None
    return parsed


@pytest.mark.parametrize(
    "url",
    [ROOT, f"{ROOT}/", ROOT.replace("https://", "https://www.")],
)
def test_category_urls_are_canonicalized(url: str) -> None:
    assert validate_category_url(url) == ROOT


@pytest.mark.parametrize(
    "url",
    [
        ROOT.replace("https", "http"),
        "https://insomnia.mk/",
        "https://insomnia.mk/all-products",
        f"{ROOT}/page-2",
        f"{ROOT}?keyword=rtx",
        f"{ROOT}#top",
        "https://insomnia.mk:8443/catalog/ram-memorii",
        "https://insomnia.mk:port/catalog/ram-memorii",
        "https://user@insomnia.mk/catalog/ram-memorii",
        "https://evil.example/catalog/ram-memorii",
    ],
)
def test_other_urls_are_rejected(url: str) -> None:
    with pytest.raises(FeedFetchError, match="InvalidUrl"):
        validate_category_url(url)


def test_card_shows_prices_stock_parts_and_the_product_photo() -> None:
    parsed = product(card(price="204 990", old="219 990"))

    data = InsomniaStrategy().get_entry_data(parsed)

    assert data.title == "Insomnia OUTLET 01"
    assert data.link == "https://insomnia.mk/products/insomnia-outlet-01"
    assert data.image_url == IMAGE
    assert data.description == "CPU: AMD Ryzen 5 5600\nRAM: 16GB DDR4-3200"
    assert data.discount_percentage == "6.8%"
    assert [(metric.label, metric.value) for metric in data.source_metrics] == [
        ("Price", "204.990 ден."),
        ("Original", "219.990 ден."),
        ("Stock", "In stock"),
    ]


@pytest.mark.parametrize(
    ("label", "text", "available"),
    [
        (("in", "На залиха"), "In stock", True),
        (("order", "Достапно за нарачка (2-5 дена)"), "To order (2-5 days)", True),
        (("order", "Достапно за нарачка"), "To order", True),
        (("out", "Нема на залиха"), "Out of stock", False),
    ],
)
def test_stock_labels_are_translated(
    label: tuple[str, str],
    text: str,
    available: bool,
) -> None:
    parsed = product(card(stock=label))

    assert (parsed.stock, parsed.available) == (text, available)


@pytest.mark.parametrize("price", ["", "0", "По договор"])
def test_card_without_a_usable_price_is_skipped(price: str) -> None:
    assert parse(card(price=price)) is None


@pytest.mark.parametrize(
    "html",
    [
        card(name=""),
        card(href="https://evil.example/products/a"),
        card(href="/catalog/ram-memorii"),
        card().replace('data-product="1"', ""),
    ],
)
def test_card_without_identity_is_rejected(html: str) -> None:
    with pytest.raises(FeedFetchError, match="InvalidProduct"):
        parse(html)


def test_card_ignores_pictures_from_elsewhere() -> None:
    html = card().replace(IMAGE, "https://evil.example/files/a.png")

    assert product(html).image_url is None


def test_discovery_reads_the_category_once_and_delivers_newest_last(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    requested = serve(monkeypatch, page(3, card(20), card(3), card(100)))

    entries, label = InsomniaStrategy().fetch_entries(ROOT)

    assert label == "Insomnia"
    assert [entry.product_id for entry in entries] == ["3", "20", "100"]
    assert requested == [f"{ROOT}/page-all"]


def test_a_sold_out_category_is_not_an_error(monkeypatch: pytest.MonkeyPatch) -> None:
    serve(monkeypatch, page(0))

    assert InsomniaStrategy().fetch_entries(ROOT)[0] == []


@pytest.mark.parametrize(
    ("document", "cause", "retryable"),
    [
        (page(None, card()), "NotAListing", False),
        (page(1001, card()), "ProductLimitExceeded", False),
        (page(2, card()), "IncompleteCatalog", True),
        (page(2, card(), card()), "DuplicateProductId", False),
    ],
)
def test_incomplete_or_unbounded_categories_are_rejected(
    monkeypatch: pytest.MonkeyPatch,
    document: str,
    cause: str,
    retryable: bool,
) -> None:
    serve(monkeypatch, document)
    client = InsomniaCatalogClient()

    with pytest.raises(FeedFetchError, match=cause) as error:
        client.fetch_products(ROOT)

    assert error.value.retryable is retryable


def test_price_monitor_survives_a_sold_out_category_and_alerts_a_drop(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    sender = RecordingSender([DiscordDeliveryResult.DELIVERED])
    feed = FeedConfig(
        id="insomnia-used",
        url=ROOT,
        webhook="https://discord.example.test/webhooks/id/token",
        strategy="insomnia",
    )
    dependencies = PriceMonitorDependencies[InsomniaCatalog](
        catalog=InsomniaCatalogClient(),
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
        monitor = InsomniaPriceMonitor(feed, replace(dependencies, snapshots=store))
        for document in (
            page(0),
            page(1, card(price="43 000")),
            page(1, card(price="39 000")),
        ):
            serve(monkeypatch, document)
            monitor.scan()

        assert len(sender.messages) == 1
        entry = sender.messages[0].entry
        assert entry.price_direction is PriceDirection.DECREASE
        assert [(metric.label, metric.value) for metric in entry.source_metrics] == [
            ("Price", "39.000 ден."),
            ("Previous", "43.000 ден."),
            ("Stock", "In stock"),
        ]
        assert store.load_price_snapshots(feed.id)[0].amount == Decimal(39000)
