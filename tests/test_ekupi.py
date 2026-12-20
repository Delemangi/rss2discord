from collections.abc import Callable, Mapping
from dataclasses import replace
from decimal import Decimal
from pathlib import Path

import pytest
from bs4 import BeautifulSoup

from rss2discord.configuration import FeedConfig
from rss2discord.delivery_store import DeliveryStore
from rss2discord.discord.client import DiscordDeliveryResult
from rss2discord.fetch_errors import FeedFetchError
from rss2discord.models import PriceDirection
from rss2discord.providers.ekupi import catalog as ekupi_catalog
from rss2discord.providers.ekupi.bounds import EKUPI_FEED_URL
from rss2discord.providers.ekupi.catalog import EkupiCatalogClient
from rss2discord.providers.ekupi.models import EkupiProduct
from rss2discord.providers.ekupi.parser import (
    parse_mkd_price,
    parse_product_card,
    validate_ekupi_url,
)
from rss2discord.providers.ekupi.prices import EkupiCatalog, EkupiPriceMonitor
from rss2discord.providers.ekupi.strategy import EkupiStrategy
from rss2discord.retries import FetchRetryPolicy, SQLiteRetryPolicy
from rss2discord.transports.price_monitor import (
    PriceAlertDelivery,
    PriceMonitorDependencies,
)
from tests.setec_price_monitor_helpers import RecordingSender

ROOT = "https://www.ekupi.mk/mk/%D0%BB%D0%B0%D0%BF%D1%82%D0%BE%D0%BF%D0%B8/c/10068"
IMAGE = "https://yekupi.blob.core.windows.net/ekupimk/300Wx300H/EK1_1.image"


def card(
    code: str,
    *,
    name: str = "Lenovo IdeaPad 3 лаптоп",
    price: str = "38.300 ден",
    old: str = "",
    brand: str = "Lenovo",
) -> str:
    href = f"/mk/%d0%bb%d0%b0%d0%bf%d1%82%d0%be%d0%bf%d0%b8/lenovo-ideapad/p/{code}"
    on_click = f"onClickData('', '{name}', '{code}', '38300.0', '{brand}', '', '')"
    return f"""
    <div class="product-item">
      <a class="thumb" href="{href}" onclick="{on_click}">
        <div class="static-stickers">
          <img class="PdpStaticSticker" src="https://yekupi.blob.core.windows.net/ekupiimages/sticker.png.image">
        </div>
        <img src="{IMAGE}" alt="{name}">
      </a>
      <div class="details">
        <a class="name" href="{href}" onclick="{on_click}"> {name}</a>
        <div class="price-block">
          <div class="item-old-price"> {old}<p class="altPrice"></p></div>
          <div class="price"> {price}<p class="altPrice"></p>
            <div class="final-price-preview"> 1.000 ден</div>
          </div>
        </div>
      </div>
    </div>"""


def page(total: int | None, *cards: str) -> str:
    results = (
        ""
        if total is None
        else f'<div class="pagination-bar-results"> {total} пронајдени производи</div>'
    )
    return f"<html><body>{results}{''.join(cards)}</body></html>"


def codes(start: int, count: int) -> list[str]:
    return [card(f"EK{index:09d}") for index in range(start, start + count)]


def serve(
    monkeypatch: pytest.MonkeyPatch,
    pages: dict[str, str],
) -> list[str]:
    requested: list[str] = []

    def fetch_html(url: str, budget: object) -> str:
        del budget
        requested.append(url)
        return pages[url]

    monkeypatch.setattr(EkupiCatalogClient, "_fetch_html", staticmethod(fetch_html))
    return requested


def test_ekupi_canonicalizes_cyrillic_and_bare_domain_category_urls() -> None:
    assert validate_ekupi_url("https://ekupi.mk/mk/лаптопи/c/10068/") == ROOT
    assert validate_ekupi_url(ROOT.lower().replace("https://www.", "https://")) == ROOT
    assert validate_ekupi_url(EKUPI_FEED_URL) == EKUPI_FEED_URL


@pytest.mark.parametrize(
    "url",
    [
        "http://www.ekupi.mk/mk/лаптопи/c/10068",
        "https://user:pw@www.ekupi.mk/mk/лаптопи/c/10068",
        "https://www.ekupi.mk:443/mk/лаптопи/c/10068",
        "https://www.ekupi.hr/mk/лаптопи/c/10068",
        "https://www.ekupi.mk/mk/лаптопи/c/10068?q=:relevance",
        "https://www.ekupi.mk/mk/лаптопи/c/10068#top",
        "https://www.ekupi.mk/hr/лаптопи/c/10068",
        "https://www.ekupi.mk/mk/c/10068",
        "https://www.ekupi.mk/mk/лаптопи/c/abc",
        "https://www.ekupi.mk/mk/../c/10068",
        "https://www.ekupi.mk/mk/лаптопи/p/EK000000001",
        "https://www.ekupi.mk/mk/%ZZ/c/10068",
    ],
)
def test_ekupi_rejects_other_urls(url: str) -> None:
    with pytest.raises(FeedFetchError, match="InvalidUrl"):
        validate_ekupi_url(url)


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("82.490 ден", Decimal(82490)),
        ("590 ден", Decimal(590)),
        ("1.234.567 ден.", Decimal(1234567)),
        ("99,50 ден", Decimal("99.50")),
        ("", None),
        ("Повикајте", None),
        ("82.49 ден", None),
    ],
)
def test_ekupi_parses_mkd_prices(text: str, expected: Decimal | None) -> None:
    assert parse_mkd_price(text) == expected


def test_ekupi_parses_a_discounted_card_without_sticker_or_basket_prices() -> None:
    document = BeautifulSoup(
        card("EK000000001", price="6.590 ден", old="8.790 ден"),
        "html.parser",
    )

    product = parse_product_card(document.select("div.product-item")[0])

    assert product is not None
    assert product.product_id == "EK000000001"
    assert product.name == "Lenovo IdeaPad 3 лаптоп"
    assert product.url == (
        "https://www.ekupi.mk/mk/%d0%bb%d0%b0%d0%bf%d1%82%d0%be%d0%bf%d0%b8"
        "/lenovo-ideapad/p/EK000000001"
    )
    assert product.price == 6590
    assert product.original_price == 8790
    assert product.brand == "Lenovo"
    assert product.image_url == IMAGE


def test_ekupi_accepts_mk_product_codes() -> None:
    document = BeautifulSoup(card("MK-12780", price="5.650\xa0ден"), "html.parser")

    product = parse_product_card(document.select("div.product-item")[0])

    assert product is not None
    assert product.product_id == "MK-12780"
    assert product.price == 5650


def test_ekupi_drops_an_original_price_that_is_not_higher() -> None:
    document = BeautifulSoup(
        card("EK000000001", price="6.590 ден", old="6.590 ден", brand=""),
        "html.parser",
    )

    product = parse_product_card(document.select("div.product-item")[0])

    assert product is not None
    assert product.original_price is None
    assert product.brand is None


@pytest.mark.parametrize(
    "html",
    [
        card("EK000000001", price=""),
        card("EK000000001", price="0 ден"),
        card("EK000000001", price="Повикајте"),
        card("EK000000001", price="<!-- 1.000 ден -->"),
    ],
)
def test_ekupi_skips_a_card_without_a_usable_price(html: str) -> None:
    document = BeautifulSoup(html, "html.parser")

    assert parse_product_card(document.select("div.product-item")[0]) is None


@pytest.mark.parametrize(
    "html",
    [
        card("EK000000001", name=""),
        card("not-a-code"),
    ],
)
def test_ekupi_rejects_cards_without_identity(html: str) -> None:
    item = BeautifulSoup(html, "html.parser").select("div.product-item")[0]

    with pytest.raises(FeedFetchError, match="InvalidProduct"):
        parse_product_card(item)


def test_ekupi_scans_every_page_of_the_category(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    requested = serve(
        monkeypatch,
        {
            ROOT: page(27, *codes(0, 25)),
            f"{ROOT}?page=2": page(27, *codes(25, 2)),
        },
    )

    products = EkupiCatalogClient().fetch_catalog(ROOT)

    assert [product.product_id for product in products] == [
        f"EK{index:09d}" for index in range(27)
    ]
    assert requested == [ROOT, f"{ROOT}?page=2"]


def test_ekupi_counts_an_unpriced_card_but_skips_it(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    serve(
        monkeypatch,
        {ROOT: page(3, *codes(0, 2), card("EK000000099", price="Повикајте"))},
    )

    products = EkupiCatalogClient().fetch_catalog(ROOT)

    assert [product.product_id for product in products] == [
        "EK000000000",
        "EK000000001",
    ]


def test_ekupi_rejects_a_landing_page(monkeypatch: pytest.MonkeyPatch) -> None:
    serve(monkeypatch, {ROOT: page(None)})

    with pytest.raises(FeedFetchError, match="NotAListing"):
        EkupiCatalogClient().fetch_catalog(ROOT)


@pytest.mark.parametrize(
    ("second_page", "cause"),
    [
        (page(28, *codes(25, 2)), "CatalogChanged"),
        (page(27, *codes(25, 1)), "IncompleteCatalog"),
        (page(27, *codes(24, 2)), "CatalogChanged"),
    ],
)
def test_ekupi_rejects_a_listing_that_changes_during_the_scan(
    monkeypatch: pytest.MonkeyPatch,
    second_page: str,
    cause: str,
) -> None:
    serve(monkeypatch, {ROOT: page(27, *codes(0, 25)), f"{ROOT}?page=2": second_page})

    with pytest.raises(FeedFetchError, match=cause) as error:
        EkupiCatalogClient().fetch_catalog(ROOT)

    assert error.value.retryable


def test_ekupi_rejects_a_category_above_the_product_limit(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    serve(monkeypatch, {ROOT: page(5001, *codes(0, 25))})

    with pytest.raises(FeedFetchError, match="ProductLimitExceeded"):
        EkupiCatalogClient().fetch_catalog(ROOT)


def test_ekupi_treats_a_redirect_as_invalid() -> None:
    class Response:
        def __init__(self) -> None:
            self.status_code = 301
            self.headers: Mapping[str, str] = {}
            self.encoding: str | None = None

        def raise_for_status(self) -> None:
            pass

    response = Response()

    with pytest.raises(FeedFetchError, match="InvalidRedirect"):
        ekupi_catalog._decode_html(response, bytearray())


def product(price: str, original: str | None = None) -> EkupiProduct:
    return EkupiProduct(
        product_id="EK000000001",
        name="Lenovo IdeaPad 3",
        url="https://www.ekupi.mk/mk/lenovo/p/EK000000001",
        image_url=IMAGE,
        brand="Lenovo",
        price=Decimal(price),
        original_price=None if original is None else Decimal(original),
    )


def test_ekupi_strategy_shows_price_original_brand_and_discount() -> None:
    data = EkupiStrategy().get_entry_data(product("6590", "8790"))

    assert [(metric.label, metric.value) for metric in data.source_metrics] == [
        ("Price", "6.590 ден."),
        ("Original", "8.790 ден."),
        ("Brand", "Lenovo"),
    ]
    assert data.discount_percentage == "25.0%"
    assert data.image_url == IMAGE


class CatalogStub:
    def __init__(self, batches: list[tuple[EkupiProduct, ...]]) -> None:
        self._batches = batches

    def fetch_catalog(
        self,
        url: str,
        *,
        retry_policy: FetchRetryPolicy,
        is_shutdown_requested: Callable[[], bool],
    ) -> tuple[EkupiProduct, ...]:
        del url, retry_policy, is_shutdown_requested
        return self._batches.pop(0)


def test_ekupi_price_monitor_baselines_then_alerts_a_drop(tmp_path: Path) -> None:
    sender = RecordingSender([DiscordDeliveryResult.DELIVERED])
    feed = FeedConfig(
        id="ekupi-laptops",
        url=ROOT,
        webhook="https://discord.example.test/webhooks/id/token",
        strategy="ekupi",
    )
    dependencies = PriceMonitorDependencies[EkupiCatalog](
        catalog=CatalogStub([(product("38300"),), (product("35000", "38300"),)]),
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
        monitor = EkupiPriceMonitor(feed, replace(dependencies, snapshots=store))
        monitor.scan()
        monitor.scan()

        assert len(sender.messages) == 1
        entry = sender.messages[0].entry
        assert entry.price_direction is PriceDirection.DECREASE
        assert [(metric.label, metric.value) for metric in entry.source_metrics] == [
            ("Price", "35.000 ден."),
            ("Previous", "38.300 ден."),
            ("Original", "38.300 ден."),
            ("Brand", "Lenovo"),
        ]
        assert str(store.load_price_snapshots("ekupi-laptops")[0].amount) == "35000"
