"""A malformed site-supplied URL must fail closed instead of raising ValueError."""

from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Final

import pytest
from bs4 import BeautifulSoup, Tag

from rss2discord.discord.images import ProductImageDownloader
from rss2discord.providers.cccenter import parser as cccenter_parser
from rss2discord.providers.ddstore import client as ddstore_client
from rss2discord.providers.gjirafa50 import http as gjirafa50_http
from rss2discord.providers.gjirafa50 import parser as gjirafa50_parser
from rss2discord.providers.hivetec import client as hivetec_client
from rss2discord.providers.neksio import client as neksio_client
from rss2discord.providers.neptun import http as neptun_http
from rss2discord.providers.pazar3 import page_validation as pazar3_validation
from rss2discord.providers.pazar3.scope import Pazar3SearchScope
from rss2discord.providers.reklama5 import page_validation as reklama5_validation
from rss2discord.providers.reklama5.scope import Reklama5SearchScope
from rss2discord.providers.setec import catalog as setec_catalog
from rss2discord.providers.setec import client as setec_client
from rss2discord.providers.woocommerce import http as woocommerce_http
from rss2discord.transports import listing_http
from rss2discord.transports.base import FeedFetchError
from tests.setec_helpers import product_payload
from tests.test_discord_images import (
    IMAGE_URL,
    SequenceImageSession,
    StubImageResponse,
)

MALFORMED: Final = "https://[malformed/path"


@pytest.mark.parametrize(
    ("join", "current_url"),
    [
        (ddstore_client._same_origin_redirect_url, "https://ddstore.mk/graphql"),
        (gjirafa50_http._same_origin_redirect, "https://gjirafa50.mk/product/search"),
        (hivetec_client._same_origin_redirect_url, "https://hivetec.mk/shop"),
        (neksio_client._same_origin_redirect_url, "https://neksio.mk/filter"),
        (neptun_http._same_origin_redirect, "https://www.neptun.mk/categories"),
        (setec_client._same_origin_redirect_url, "https://setec.mk/api"),
        (
            lambda current, location: woocommerce_http._same_origin_redirect_url(
                current,
                location,
                "shop.example.mk",
            ),
            "https://shop.example.mk/wp-json/wc/store/products",
        ),
    ],
)
def test_redirect_helpers_reject_malformed_location(
    join: Callable[[str, str], str],
    current_url: str,
) -> None:
    with pytest.raises(FeedFetchError) as raised:
        join(current_url, MALFORMED)

    assert raised.value.cause_type == "InvalidRedirect"


@dataclass(frozen=True, slots=True)
class _RedirectResponse:
    url: str
    status_code: int = 302
    headers: dict[str, str] = field(default_factory=lambda: {"location": MALFORMED})


def test_listing_redirect_rejects_malformed_location() -> None:
    config = listing_http.ListingHttpConfig(
        label="Listing",
        max_response_bytes=1,
        user_agent="test",
        challenge_cause="AccessChallenge",
    )

    with pytest.raises(FeedFetchError) as raised:
        listing_http._redirect_target(
            _RedirectResponse("https://www.pazar3.mk/oglasi/elektronika"),
            None,  # type: ignore[arg-type]
            config,
            lambda _: True,
        )

    assert raised.value.cause_type == "InvalidRedirect"


def _paginator_link() -> Tag:
    soup = BeautifulSoup(f'<a href="{MALFORMED}" page-no="2">2</a>', "html.parser")
    link = soup.a
    assert link is not None
    return link


def test_pazar3_paginator_rejects_malformed_link() -> None:
    request = Pazar3SearchScope.from_url(
        "https://www.pazar3.mk/oglasi/elektronika/prodazba",
    ).page_request(1)

    with pytest.raises(FeedFetchError) as raised:
        pazar3_validation._validate_paginator_link(_paginator_link(), request)

    assert raised.value.cause_type == "InvalidPaginator"


def test_reklama5_paginator_rejects_malformed_link() -> None:
    request = Reklama5SearchScope.from_url(
        "https://reklama5.mk/Search?cat=584&sell=1&buy=0&trade=0",
    ).page_request(1)

    with pytest.raises(FeedFetchError) as raised:
        reklama5_validation._validate_paginator_link(f"{MALFORMED}?page=2", request)

    assert raised.value.cause_type == "InvalidPaginator"


def test_gjirafa50_product_url_rejects_malformed_link() -> None:
    with pytest.raises(FeedFetchError) as raised:
        gjirafa50_parser._product_url(MALFORMED, "https://gjirafa50.mk/")

    assert raised.value.cause_type == "InvalidProductUrl"


def test_cccenter_image_url_ignores_malformed_link() -> None:
    assert cccenter_parser._safe_image_url(MALFORMED) is None


def test_image_downloader_ignores_malformed_redirect() -> None:
    session = SequenceImageSession(
        [
            StubImageResponse(
                chunks=(b"",),
                status_code=302,
                headers={"location": MALFORMED},
            ),
        ],
    )

    image = ProductImageDownloader(session, source="anhoch").download(IMAGE_URL)

    assert image is None


@pytest.mark.parametrize(
    "handle",
    [MALFORMED, "//[malformed", "https://example.test/x", "..", "a/b", ""],
)
def test_setec_product_with_unsafe_handle_is_skipped(handle: str) -> None:
    assert setec_catalog._validate_product(product_payload("1", handle)) is None


def test_setec_product_with_slug_handle_is_kept() -> None:
    product = setec_catalog._validate_product(
        product_payload("1", "bosch-tsm6a013b-1"),
    )

    assert product is not None
