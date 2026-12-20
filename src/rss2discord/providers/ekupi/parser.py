"""Parse eKupi category URLs, listing pages, product cards and MKD prices."""

from __future__ import annotations

import re
from datetime import UTC, datetime
from decimal import Decimal, InvalidOperation
from typing import Final
from urllib.parse import quote, unquote, urlsplit, urlunsplit

from bs4 import BeautifulSoup, Comment, NavigableString, Tag

from rss2discord.fetch_errors import FeedFetchError
from rss2discord.providers.ekupi.bounds import (
    EKUPI_ACCEPTED_HOSTS,
    EKUPI_HOST,
    EKUPI_IMAGE_HOST,
    EKUPI_LABEL,
    EKUPI_ORIGIN,
)
from rss2discord.providers.ekupi.models import EkupiProduct

__all__ = [
    "HTML_PARSER",
    "parse_mkd_price",
    "parse_product_card",
    "parse_products",
    "parse_total_products",
    "validate_ekupi_url",
]

HTML_PARSER: Final = "html.parser"
# A category listing: /mk/<one or more slug segments>/c/<numeric category ID>.
_CATEGORY_PATH_RE: Final = re.compile(r"^/mk(?:/[^/]+)+/c/\d+$")
# eKupi codes are EK000123456; some catalog items use MK-12345.
_PRODUCT_PATH_RE: Final = re.compile(r"^/mk(?:/[^/]+)+/p/(EK\d+|MK-\d+)$")
_PRICE_RE: Final = re.compile(r"^(\d{1,3}(?:\.\d{3})*|\d+)(?:,(\d{1,2}))?\s*ден\.?$")
_TOTAL_RE: Final = re.compile(r"^(\d[\d.]*)\s+пронајдени\s+производи$")
# onClickData('list', 'name', 'code', 'price', 'brand', ...); arguments may
# contain backslash-escaped quotes.
_ARGUMENT: Final = r"'((?:[^'\\]|\\.)*)'"
_ON_CLICK_RE: Final = re.compile(
    rf"onClickData\(\s*{_ARGUMENT}\s*,\s*{_ARGUMENT}\s*,\s*{_ARGUMENT}"
    rf"\s*,\s*{_ARGUMENT}\s*,\s*{_ARGUMENT}",
)


def validate_ekupi_url(url: str) -> str:
    """Return the canonical URL of one credential-free eKupi category listing."""
    try:
        parsed = urlsplit(url)
        port = parsed.port
        path = unquote(parsed.path, errors="strict")
    except ValueError:  # UnicodeDecodeError included
        raise FeedFetchError(EKUPI_LABEL, "InvalidUrl") from None
    path = path.removesuffix("/")
    if (
        parsed.scheme != "https"
        or parsed.hostname not in EKUPI_ACCEPTED_HOSTS
        or port is not None
        or parsed.username is not None
        or parsed.password is not None
        or parsed.query
        or parsed.fragment
        or "\\" in path
        # An escape that did not decode, such as %ZZ.
        or "%" in path
        or any(segment in {".", ".."} for segment in path.split("/"))
        or not _CATEGORY_PATH_RE.fullmatch(path)
    ):
        raise FeedFetchError(EKUPI_LABEL, "InvalidUrl")
    return urlunsplit(("https", EKUPI_HOST, quote(path, safe="/"), "", ""))


def parse_mkd_price(text: str) -> Decimal | None:
    """Parse an eKupi MKD price such as ``82.490 ден``."""
    match = _PRICE_RE.fullmatch(" ".join(text.split()))
    if match is None:
        return None
    whole, fraction = match.groups()
    try:
        return Decimal(f"{whole.replace('.', '')}.{fraction or '0'}")
    except InvalidOperation:
        return None


def parse_total_products(document: BeautifulSoup) -> int | None:
    """Return the listing's product total, or None when the page is not a listing."""
    results = document.select_one(".pagination-bar-results")
    if results is None:
        return None
    match = _TOTAL_RE.fullmatch(" ".join(results.get_text().split()))
    if match is None:
        raise FeedFetchError(EKUPI_LABEL, "InvalidPaginator")
    return int(match.group(1).replace(".", ""))


def parse_products(
    document: BeautifulSoup,
    *,
    observed_at: datetime | None = None,
) -> tuple[int, list[EkupiProduct]]:
    """Return the page's card count and its priced products.

    A product listed without a usable price is skipped rather than failing
    the whole category; the card count still proves the page was complete.
    """
    cards = document.select("div.product-item")
    products = [
        product
        for card in cards
        if (product := parse_product_card(card, observed_at=observed_at)) is not None
    ]
    return len(cards), products


def parse_product_card(
    card: Tag,
    *,
    observed_at: datetime | None = None,
) -> EkupiProduct | None:
    """Parse one listing card; None when it has no usable price.

    A card without a product link, code or name is invalid.
    """
    link = card.select_one("a.name[href]")
    if link is None:
        raise FeedFetchError(EKUPI_LABEL, "InvalidProduct")
    href = link.get("href")
    if not isinstance(href, str):
        raise FeedFetchError(EKUPI_LABEL, "InvalidProduct")
    match = _PRODUCT_PATH_RE.fullmatch(href)
    name = " ".join(link.get_text().split())
    price = _price_text(card, ".price-block > .price")
    if match is None or not name:
        raise FeedFetchError(EKUPI_LABEL, "InvalidProduct")
    if price is None or price <= 0:
        return None
    original = _price_text(card, ".price-block > .item-old-price")
    return EkupiProduct(
        product_id=match.group(1),
        name=name,
        url=f"{EKUPI_ORIGIN}{href}",
        image_url=_image_url(card),
        brand=_brand(link),
        price=price,
        original_price=original if original is not None and original > price else None,
        observed_at=observed_at or datetime.now(UTC),
    )


def _price_text(card: Tag, selector: str) -> Decimal | None:
    element = card.select_one(selector)
    if element is None:
        return None
    # Only the element's own text: nested blocks hold other currencies or
    # conditional basket prices.
    text = "".join(
        child
        for child in element.children
        if isinstance(child, NavigableString) and not isinstance(child, Comment)
    ).strip()
    return parse_mkd_price(text) if text else None


def _brand(link: Tag) -> str | None:
    on_click = link.get("onclick")
    if not isinstance(on_click, str):
        return None
    match = _ON_CLICK_RE.search(on_click)
    if match is None:
        return None
    brand = match.group(5).replace("\\'", "'").strip()
    return brand or None


def _image_url(card: Tag) -> str | None:
    for image in card.select("a.thumb img[src]"):
        if "PdpStaticSticker" in image.get_attribute_list("class"):
            continue
        source = image.get("src")
        if not isinstance(source, str):
            continue
        try:
            parsed = urlsplit(source)
        except ValueError:
            return None
        if parsed.scheme == "https" and parsed.hostname == EKUPI_IMAGE_HOST:
            return source
        return None
    return None
