"""Parse Laptop.mk category URLs, listing totals and product cards."""

from __future__ import annotations

import re
from datetime import datetime
from decimal import Decimal
from typing import Final
from urllib.parse import urlencode, urlsplit

from bs4 import BeautifulSoup, Tag

from rss2discord.fetch_errors import FeedFetchError
from rss2discord.providers.laptop_mk.bounds import (
    COMPUTER_MK_HOST,
    LAPTOP_MK_HOSTS,
    LAPTOP_MK_LABEL,
)
from rss2discord.providers.laptop_mk.models import LaptopMkProduct

HTML_PARSER: Final = "html.parser"
_CATEGORY_PATH_RE: Final = re.compile(r"/[A-Za-z0-9][A-Za-z0-9_-]{0,120}")
_PRODUCT_PATH_RE: Final = re.compile(r"(?:/[A-Za-z0-9][A-Za-z0-9._-]{0,250}){1,3}")
_PRODUCT_ID_RE: Final = re.compile(r"cart\.add\('(\d{1,12})'")
_PRICE_RE: Final = re.compile(r"(\d{1,3}(?:,\d{3})*|\d{1,9})\s*ден\.?")
_TOTAL_RE: Final = re.compile(r"вкупно:\s*(\d{1,7})")
_BRAND_LABEL: Final = "Бренд:"
_SKU_LABEL: Final = "Шифра:"


def validate_category_url(url: str) -> str:
    """Return the canonical URL of one credential-free Laptop.mk category."""
    try:
        parsed = urlsplit(url)
        port = parsed.port
    except ValueError:
        raise FeedFetchError(LAPTOP_MK_LABEL, "InvalidUrl") from None
    path = parsed.path.removesuffix("/")
    host = (parsed.hostname or "").removeprefix("www.")
    if (
        parsed.scheme != "https"
        or host not in LAPTOP_MK_HOSTS
        or port is not None
        or parsed.username is not None
        or parsed.password is not None
        or parsed.query
        or parsed.fragment
        or _CATEGORY_PATH_RE.fullmatch(path) is None
    ):
        raise FeedFetchError(LAPTOP_MK_LABEL, "InvalidUrl")
    return f"https://{host}{path}"


def is_paged_shop(root: str) -> bool:
    """Computer.mk's robots.txt forbids the sort and page size parameters."""
    return urlsplit(root).hostname == COMPUTER_MK_HOST


def in_stock_page_url(root: str, page: int) -> str:
    return f"{root}?{urlencode({'fq': 1, 'page': page})}"


def listing_url(root: str, *, sort: tuple[str, str], limit: int) -> str:
    key, order = sort
    return f"{root}?{urlencode({'limit': limit, 'sort': key, 'order': order})}"


def parse_total_products(document: BeautifulSoup) -> int | None:
    """Return the category's product count from its pagination summary."""
    # The summary ("од 1 до 100 | вкупно: 391 производи") moves between theme
    # containers, so read it from whichever text node carries it.
    for text in document.find_all(string=_TOTAL_RE):
        match = _TOTAL_RE.search(" ".join(str(text).split()))
        if match is not None:
            return int(match.group(1))
    return None


def parse_products(
    document: BeautifulSoup,
    *,
    observed_at: datetime,
) -> tuple[int, list[LaptopMkProduct]]:
    """Return the card count and the cards that have a usable price."""
    cards = document.select("div.product-layout")
    products = [parse_product_card(card, observed_at=observed_at) for card in cards]
    return len(cards), [product for product in products if product is not None]


def parse_product_card(
    card: Tag,
    *,
    observed_at: datetime,
) -> LaptopMkProduct | None:
    """Parse one card; None when it shows no usable price."""
    id_match = _PRODUCT_ID_RE.search(str(card))
    if id_match is None:
        raise FeedFetchError(LAPTOP_MK_LABEL, "InvalidProduct")
    link = card.select_one(".name a[href]")
    if link is None:
        raise FeedFetchError(LAPTOP_MK_LABEL, "InvalidProduct")
    url = _product_url(link.get("href"))
    name = " ".join(link.get_text().split())
    if url is None or not name:
        raise FeedFetchError(LAPTOP_MK_LABEL, "InvalidProduct")
    price = _amount(card.select_one(".price .price-new, .price .price-normal"))
    if price is None or price <= 0:
        return None
    original = _amount(card.select_one(".price .price-old"))
    return LaptopMkProduct(
        product_id=id_match.group(1),
        name=name,
        url=url,
        image_url=_image_url(card),
        price=price,
        original_price=original if original is not None and original > price else None,
        available="out-of-stock" not in card.get_attribute_list("class"),
        brand=_stat(card, _BRAND_LABEL),
        sku=_stat(card, _SKU_LABEL),
        observed_at=observed_at,
    )


def _product_url(href: object) -> str | None:
    if not isinstance(href, str):
        return None
    try:
        parsed = urlsplit(href)
        port = parsed.port
    except ValueError:
        return None
    if (
        parsed.scheme != "https"
        or parsed.hostname not in LAPTOP_MK_HOSTS
        or port is not None
        or parsed.username is not None
        or parsed.password is not None
        or ".." in parsed.path
        or _PRODUCT_PATH_RE.fullmatch(parsed.path) is None
    ):
        return None
    # Listing links carry the listing's query (limit, sort); drop it.
    return f"https://{parsed.hostname}{parsed.path}"


def _amount(tag: Tag | None) -> Decimal | None:
    if tag is None:
        return None
    match = _PRICE_RE.fullmatch(" ".join(tag.get_text().split()))
    if match is None:
        return None
    return Decimal(match.group(1).replace(",", ""))


def _stat(card: Tag, label: str) -> str | None:
    for tag in card.select(".stats .stats-label"):
        if " ".join(tag.get_text().split()) != label:
            continue
        value = tag.find_next_sibling("span")
        if value is None:
            return None
        text = " ".join(value.get_text().split())
        return text or None
    return None


def _image_url(card: Tag) -> str | None:
    image = card.select_one("img.img-first")
    if image is None:
        return None
    # Most cards lazy-load: src is a placeholder and data-src the real image.
    for attribute in ("data-src", "src"):
        url = _first_party_image(image.get(attribute))
        if url is not None:
            return url
    return None


def _first_party_image(src: object) -> str | None:
    if not isinstance(src, str):
        return None
    try:
        parsed = urlsplit(src)
        port = parsed.port
    except ValueError:
        return None
    if (
        parsed.scheme != "https"
        or parsed.hostname not in LAPTOP_MK_HOSTS
        or port is not None
        or parsed.username is not None
        or parsed.password is not None
        or not parsed.path.startswith("/image/")
        or ".." in parsed.path
        or parsed.query
        or parsed.fragment
    ):
        return None
    return src
