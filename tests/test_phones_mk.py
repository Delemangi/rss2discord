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
from rss2discord.providers.phones_mk.catalog import PhonesMkCatalogClient
from rss2discord.providers.phones_mk.models import PhonesMkModel
from rss2discord.providers.phones_mk.parser import (
    parse_model_card,
    validate_listing_url,
)
from rss2discord.providers.phones_mk.prices import (
    PhonesMkCatalog,
    PhonesMkPriceMonitor,
)
from rss2discord.providers.phones_mk.strategy import PhonesMkStrategy
from rss2discord.retries import FetchRetryPolicy, SQLiteRetryPolicy
from rss2discord.transports import paced_scan
from rss2discord.transports.price_monitor import (
    PriceAlertDelivery,
    PriceMonitorDependencies,
)
from tests.setec_price_monitor_helpers import RecordingSender

ROOT = "https://phones.mk/"
IMAGE_HOST = "https://phones-mk-images.s3.eu-central-1.amazonaws.com"
NOW = datetime(2026, 12, 20, tzinfo=UTC)


def card(
    model_id: int,
    *,
    slug: str | None = None,
    name: str | None = None,
    price: str = "18.490",
    offers: str = "141 понуди",
) -> str:
    slug = slug or f"model_{model_id}"
    name = f"Model {model_id}" if name is None else name
    image = f"{IMAGE_HOST}/{model_id}/{slug}_200thumbnail.jpg"
    return f"""
    <a class="product-link" href="/{model_id}/{slug}/" title="{name}">
      <div class="product-container">
        <img class="product-image" src="{image}" alt="{name}">
        <span class="product-name">{name}</span>
        <span class="den-text">од</span> <span class="product-price">{price}</span>
        <span class="den-text">ден.</span>
        <div class="product-offers">{offers}</div>
      </div>
    </a>"""


def page(*cards: str, last_page: int = 1) -> str:
    links = "".join(
        f'<a href="?page={number}">{number}</a>' for number in range(2, last_page + 1)
    )
    return f'<div id="grid-of-products">{"".join(cards)}</div><div>{links}</div>'


def full_page(start: int, *, last_page: int) -> str:
    return page(*(card(start + index) for index in range(12)), last_page=last_page)


def serve(monkeypatch: pytest.MonkeyPatch, pages: Mapping[str, str]) -> list[str]:
    requested: list[str] = []

    def fetch(_scan: object, url: str) -> bytes:
        requested.append(url)
        return pages[url.removeprefix("https://phones.mk/")].encode()

    monkeypatch.setattr(paced_scan.PacedScan, "fetch", fetch)
    return requested


def client() -> PhonesMkCatalogClient:
    return PhonesMkCatalogClient(sleep=lambda _: None)


def retry_policy() -> FetchRetryPolicy:
    return FetchRetryPolicy(sleep=lambda _: True, on_retry=lambda *_: None)


def parse(html: str) -> PhonesMkModel | None:
    document = BeautifulSoup(html, "html.parser")
    return parse_model_card(document.select("a.product-link")[0], observed_at=NOW)


@pytest.mark.parametrize(
    ("url", "device_type"),
    [
        ("https://phones.mk/", None),
        ("https://phones.mk", None),
        ("https://www.phones.mk/?device_type=tablets", "tablets"),
        ("https://phones.mk/?device_type=earphones", "earphones"),
    ],
)
def test_phones_mk_accepts_device_listings(url: str, device_type: str | None) -> None:
    assert validate_listing_url(url) == device_type


@pytest.mark.parametrize(
    "url",
    [
        "http://phones.mk/",
        "https://phones.mk/?device_type=laptops",
        "https://phones.mk/?device_type=tablets&device_type=earphones",
        "https://phones.mk/?sort=najnovo",
        "https://phones.mk/104194/samsung_galaxy_a57/",
        "https://phones.mk:8443/",
        "https://user@phones.mk/",
        "https://phones.mk/#top",
        "https://evil.example/",
    ],
)
def test_phones_mk_rejects_other_urls(url: str) -> None:
    with pytest.raises(FeedFetchError, match="InvalidUrl"):
        validate_listing_url(url)


def test_phones_mk_parses_a_model_card() -> None:
    model = parse(card(103699, slug="nokia_105_(2024)", name="Nokia 105 (2024)"))

    assert model is not None
    assert model.model_id == "103699"
    assert model.name == "Nokia 105 (2024)"
    assert model.url == "https://phones.mk/103699/nokia_105_(2024)/"
    assert model.image_url == f"{IMAGE_HOST}/103699/nokia_105_(2024)_200thumbnail.jpg"
    assert model.price == Decimal(18490)
    assert model.offers == 141


def test_phones_mk_encodes_a_slug_with_a_non_breaking_space() -> None:
    model = parse(card(102280, slug="garmin_forerunner\xa0165_music"))

    assert model is not None
    assert model.url == "https://phones.mk/102280/garmin_forerunner%C2%A0165_music/"


@pytest.mark.parametrize("offers", ["1 понуда", "141 понуди"])
def test_phones_mk_reads_singular_and_plural_offer_counts(offers: str) -> None:
    model = parse(card(1, offers=offers))

    assert model is not None
    assert model.offers == int(offers.split(maxsplit=1)[0])


@pytest.mark.parametrize("price", ["", "0", "по договор", "18,490"])
def test_phones_mk_skips_a_card_without_a_usable_price(price: str) -> None:
    assert parse(card(1, price=price)) is None


@pytest.mark.parametrize(
    "html",
    [card(1, name=""), card(1, slug=".."), card(1, slug="a?b"), card(1, slug="a b")],
)
def test_phones_mk_rejects_a_card_without_identity(html: str) -> None:
    item = BeautifulSoup(html, "html.parser").select("a.product-link")[0]

    with pytest.raises(FeedFetchError, match="InvalidModel"):
        parse_model_card(item, observed_at=NOW)


def test_phones_mk_drops_an_image_from_another_host() -> None:
    html = card(1).replace(IMAGE_HOST, "https://evil.example")

    model = parse(html)

    assert model is not None
    assert model.image_url is None


def test_phones_mk_scans_every_page_of_the_listing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    requested = serve(
        monkeypatch,
        {
            "?device_type=tablets": full_page(1, last_page=3),
            "?device_type=tablets&page=2": full_page(13, last_page=3),
            "?device_type=tablets&page=3": page(card(25), last_page=2),
        },
    )

    models = client().fetch_catalog(
        "https://phones.mk/?device_type=tablets",
        retry_policy=retry_policy(),
        is_shutdown_requested=lambda: False,
    )

    assert [model.model_id for model in models] == [
        str(number) for number in range(1, 26)
    ]
    assert len(requested) == 3


def test_phones_mk_discovery_reads_the_newest_pages_oldest_first(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    requested = serve(
        monkeypatch,
        {
            "?sort=najnovo": full_page(1, last_page=31),
            "?sort=najnovo&page=2": full_page(13, last_page=31),
        },
    )

    entries, label = PhonesMkStrategy().fetch_entries(ROOT)

    assert label == "Phones.mk"
    assert len(requested) == 2
    assert entries[0].model_id == "24"
    assert entries[-1].model_id == "1"


@pytest.mark.parametrize(
    ("second_page", "cause"),
    [
        (
            page(*(card(number) for number in range(13, 24)), last_page=3),
            "IncompleteCatalog",
        ),
        (full_page(13, last_page=4), "CatalogChanged"),
        (full_page(12, last_page=3), "CatalogChanged"),
    ],
)
def test_phones_mk_retries_a_listing_that_changes_during_the_scan(
    monkeypatch: pytest.MonkeyPatch,
    second_page: str,
    cause: str,
) -> None:
    serve(
        monkeypatch,
        {
            "": full_page(1, last_page=3),
            "?page=2": second_page,
            "?page=3": page(card(25), last_page=2),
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


def test_phones_mk_rejects_a_listing_above_the_page_limit(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    serve(monkeypatch, {"?sort=najnovo": full_page(1, last_page=101)})
    catalog_client = client()

    with pytest.raises(FeedFetchError, match="PageLimitExceeded"):
        catalog_client.fetch_latest_products(ROOT)


def test_phones_mk_card_shows_the_lowest_price_and_offer_count() -> None:
    model = parse(card(7, price="64.990", offers="12 понуди"))
    assert model is not None

    data = PhonesMkStrategy().get_entry_data(model)

    assert data.link == "https://phones.mk/7/model_7/"
    assert [(metric.label, metric.value) for metric in data.source_metrics] == [
        ("From", "64.990 ден."),
        ("Offers", "12"),
    ]


class CatalogStub:
    def __init__(self, batches: list[tuple[PhonesMkModel, ...]]) -> None:
        self._batches = batches

    def fetch_catalog(
        self,
        url: str,
        *,
        retry_policy: FetchRetryPolicy,
        is_shutdown_requested: Callable[[], bool],
    ) -> tuple[PhonesMkModel, ...]:
        del url, retry_policy, is_shutdown_requested
        return self._batches.pop(0)


def test_phones_mk_price_monitor_alerts_a_lower_cheapest_offer(tmp_path: Path) -> None:
    def model(price: str) -> PhonesMkModel:
        parsed = parse(card(7, price=price, offers="12 понуди"))
        assert parsed is not None
        return parsed

    sender = RecordingSender([DiscordDeliveryResult.DELIVERED])
    feed = FeedConfig(
        id="phones-mk-phones",
        url=ROOT,
        webhook="https://discord.example.test/webhooks/id/token",
        strategy="phones_mk",
    )
    dependencies = PriceMonitorDependencies[PhonesMkCatalog](
        catalog=CatalogStub([(model("64.990"),), (model("59.990"),)]),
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
        monitor = PhonesMkPriceMonitor(feed, replace(dependencies, snapshots=store))
        monitor.scan()
        monitor.scan()

        assert len(sender.messages) == 1
        entry = sender.messages[0].entry
        assert entry.price_direction is PriceDirection.DECREASE
        assert [(metric.label, metric.value) for metric in entry.source_metrics] == [
            ("Lowest", "59.990 ден."),
            ("Previous", "64.990 ден."),
            ("Offers", "12"),
        ]
