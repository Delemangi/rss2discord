"""Every shop skips a malformed product instead of failing its whole scan."""

from __future__ import annotations

import pytest
import requests
from pydantic import BaseModel, TypeAdapter, ValidationError

from rss2discord.providers.anhoch.catalog import AnhochCatalogClient
from rss2discord.providers.ddstore import client as ddstore_http
from rss2discord.providers.ddstore.catalog import DDStoreCatalogClient
from rss2discord.providers.hivetec import transport as hivetec_transport
from rss2discord.providers.hivetec.catalog import HivetecCatalogClient
from rss2discord.providers.neksio.models import NeksioCatalogPage
from rss2discord.providers.neptun.catalog import NeptunCatalogClient
from rss2discord.providers.tolerant_items import (
    TolerantItems,
    malformed_count,
    valid_items,
)
from tests import (
    anhoch_helpers,
    ddstore_helpers,
    hivetec_helpers,
    neksio_helpers,
    neptun_helpers,
)
from tests.fakes import StubResponse


class Item(BaseModel):
    id: int


ITEMS: TypeAdapter[tuple[Item | None, ...]] = TypeAdapter(TolerantItems[Item])


def payloads(count: int, malformed: int) -> list[dict[str, object]]:
    return [{"id": "broken" if index < malformed else index} for index in range(count)]


@pytest.mark.parametrize(("count", "malformed"), [(0, 0), (2, 1), (19, 1), (100, 10)])
def test_a_few_malformed_items_keep_their_place_as_none(
    count: int,
    malformed: int,
) -> None:
    items = ITEMS.validate_python(payloads(count, malformed))

    assert len(items) == count
    assert malformed_count(items) == malformed
    assert [item.id for item in valid_items(items)] == list(range(malformed, count))


@pytest.mark.parametrize(("count", "malformed"), [(1, 1), (10, 2), (100, 11)])
def test_many_malformed_items_fail_the_page(count: int, malformed: int) -> None:
    raw = payloads(count, malformed)
    with pytest.raises(ValidationError, match="too many malformed items"):
        ITEMS.validate_python(raw)


def test_a_skipped_item_is_logged_with_its_id_and_invalid_field(
    caplog: pytest.LogCaptureFixture,
) -> None:
    ITEMS.validate_json(b'[{"id": 1}, {"id": "x\\n"}]')
    ITEMS.validate_json(b'[{"id": 1}, "text"]')

    assert caplog.messages == [
        r"Skipped malformed product 'x\n' (invalid: id)",
        "Skipped malformed product without an ID (invalid: product)",
    ]


def test_anhoch_skips_a_malformed_product(monkeypatch: pytest.MonkeyPatch) -> None:
    broken = {**anhoch_helpers.product_payload(1, "p-1"), "selling_price": None}
    page = anhoch_helpers.page_payload(
        1,
        1,
        [broken, anhoch_helpers.product_payload(2, "p-2")],
    )
    monkeypatch.setattr(
        requests,
        "get",
        anhoch_helpers.RecordingGet([StubResponse(page), StubResponse(page)]),
    )
    client = AnhochCatalogClient()

    catalog = client.fetch_catalog(
        anhoch_helpers.CATALOG_URL,
        retry_policy=anhoch_helpers.no_wait_fetch_retry_policy(),
        is_shutdown_requested=lambda: False,
    )
    latest = client.fetch_latest_products(anhoch_helpers.CATALOG_URL)

    assert [product.id for product in catalog] == [2]
    assert [product.id for product in latest] == [2]


def test_ddstore_skips_a_malformed_product(monkeypatch: pytest.MonkeyPatch) -> None:
    broken = {**ddstore_helpers.product_payload("1"), "price_range": None}
    page = ddstore_helpers.catalog_payload(
        2,
        [broken, ddstore_helpers.product_payload("2")],
        current_page=1,
    )
    post = ddstore_helpers.RecordingPost([StubResponse(page)])
    monkeypatch.setattr(ddstore_http, "_create_session", lambda: post)

    products = DDStoreCatalogClient().fetch_catalog(
        ddstore_helpers.CATALOG_URL,
        retry_policy=ddstore_helpers.no_wait_fetch_retry_policy(),
        is_shutdown_requested=lambda: False,
    )

    assert [product.uid for product in products] == ["2"]


def test_neptun_skips_a_malformed_product(monkeypatch: pytest.MonkeyPatch) -> None:
    broken = {**neptun_helpers.product_payload(1), "ActualPrice": None}
    page = StubResponse(
        neptun_helpers.products_payload(
            2,
            [broken, neptun_helpers.product_payload(2)],
        ),
    )
    category = StubResponse(neptun_helpers.category_html())
    spy = neptun_helpers.RecordingRequests([category, page, category, page])
    monkeypatch.setattr(requests, "get", spy.get)
    monkeypatch.setattr(requests, "post", spy.post)
    client = NeptunCatalogClient()

    catalog = client.fetch_catalog(
        neptun_helpers.CATEGORY_URL,
        retry_policy=neptun_helpers.no_wait_retry_policy(),
        is_shutdown_requested=lambda: False,
    )
    latest = client.fetch_latest_products(neptun_helpers.CATEGORY_URL)

    assert [product.id for product in catalog] == [2]
    assert [product.id for product in latest] == [2]


def test_hivetec_skips_a_malformed_product(monkeypatch: pytest.MonkeyPatch) -> None:
    broken = {**hivetec_helpers.product_payload(3), "prices": None}
    page = StubResponse(
        hivetec_helpers.products_payload(
            [broken, hivetec_helpers.product_payload(2)],
        ),
        headers={"X-WP-Total": "2", "X-WP-TotalPages": "1"},
    )
    dates = StubResponse(hivetec_helpers.dates_payload([3, 2]))
    get = hivetec_helpers.RecordingGet([page, page, dates])
    monkeypatch.setattr(hivetec_transport, "_perform_request", get)
    client = HivetecCatalogClient()

    catalog = client.fetch_catalog(
        hivetec_helpers.SHOP_URL,
        retry_policy=hivetec_helpers.no_wait_fetch_retry_policy(),
        is_shutdown_requested=lambda: False,
    )
    latest = client.fetch_latest_products(hivetec_helpers.SHOP_URL)

    assert [product.id for product in catalog] == [2]
    assert [(item.product.id, item.published_at.hour) for item in latest] == [(2, 2)]


def test_neksio_page_skips_a_malformed_card() -> None:
    broken = neksio_helpers.product_card(1)
    broken["imagePath"] = ""

    page = NeksioCatalogPage.model_validate_json(
        neksio_helpers.page_payload(
            5,
            1,
            1,
            2,
            [broken, neksio_helpers.product_card(2)],
        ),
    )

    assert [card.product_id for card in valid_items(page.product_cards)] == [2]
