"""Parse RiverSoft category URLs, listing totals and product tiles."""

from __future__ import annotations

import json
import re
from datetime import datetime
from decimal import Decimal
from typing import Final
from urllib.parse import unquote, urlencode, urlsplit

from bs4 import BeautifulSoup, Comment, NavigableString, Tag

from rss2discord.fetch_errors import FeedFetchError
from rss2discord.providers.riversoft.bounds import (
    RIVERSOFT_HOST,
    RIVERSOFT_IN_STOCK,
    RIVERSOFT_LABEL,
    RIVERSOFT_ORIGIN,
)
from rss2discord.providers.riversoft.models import RiverSoftProduct

HTML_PARSER: Final = "html.parser"
_CATEGORY_PATH_RE: Final = re.compile(
    r"/product-category(?:/[a-z0-9][a-z0-9-]{0,120}){1,6}/",
)
_PRODUCT_PATH_RE: Final = re.compile(r"/product/([a-z0-9][a-z0-9-]{0,250})/")
_PRICE_RE: Final = re.compile(r"\d{1,3}(?:\.\d{3})*|\d{1,9}")


def validate_category_url(url: str) -> str:
    """Return the canonical URL of one credential-free RiverSoft category."""
    try:
        parsed = urlsplit(url)
        port = parsed.port
    except ValueError:
        raise FeedFetchError(RIVERSOFT_LABEL, "InvalidUrl") from None
    path = parsed.path if parsed.path.endswith("/") else f"{parsed.path}/"
    if (
        parsed.scheme != "https"
        or parsed.hostname not in {RIVERSOFT_HOST, f"www.{RIVERSOFT_HOST}"}
        or port is not None
        or parsed.username is not None
        or parsed.password is not None
        or parsed.query
        or parsed.fragment
        or unquote(path) != path
        or _CATEGORY_PATH_RE.fullmatch(path) is None
    ):
        raise FeedFetchError(RIVERSOFT_LABEL, "InvalidUrl")
    return f"{RIVERSOFT_ORIGIN}{path}"


def listing_page_url(root: str, page: int, *, sort: str) -> str:
    query: dict[str, str | int] = {"sort": sort}
    if page > 1:
        query["page"] = page
    return f"{root}?{urlencode(query)}"


def parse_total_products(document: BeautifulSoup) -> int | None:
    """Return the category's product count from its schema.org ItemList."""
    for script in document.select('script[type="application/ld+json"]'):
        try:
            data = json.loads(script.get_text())
        except ValueError:
            continue
        if isinstance(data, dict) and data.get("@type") == "ItemList":
            total = data.get("numberOfItems")
            if isinstance(total, int) and not isinstance(total, bool) and total >= 0:
                return total
            raise FeedFetchError(RIVERSOFT_LABEL, "InvalidPaginator")
    return None


def parse_products(
    document: BeautifulSoup,
    *,
    observed_at: datetime,
) -> tuple[int, list[RiverSoftProduct]]:
    """Return the tile count and the tiles that have a usable price."""
    tiles = document.select("article.tile")
    products = [parse_product_tile(tile, observed_at=observed_at) for tile in tiles]
    return len(tiles), [product for product in products if product is not None]


def parse_product_tile(
    tile: Tag,
    *,
    observed_at: datetime,
) -> RiverSoftProduct | None:
    """Parse one tile; None when it shows no usable price."""
    link = tile.select_one("a.tile__name[href]")
    if link is None:
        raise FeedFetchError(RIVERSOFT_LABEL, "InvalidProduct")
    href = link.get("href")
    match = _PRODUCT_PATH_RE.fullmatch(href) if isinstance(href, str) else None
    name = " ".join(link.get_text().split())
    if match is None or not name:
        raise FeedFetchError(RIVERSOFT_LABEL, "InvalidProduct")
    price = _amount(tile.select_one(".tile__prices .price"))
    if price is None or price <= 0:
        return None
    original = _amount(tile.select_one(".tile__prices .was"))
    return RiverSoftProduct(
        product_id=match.group(1),
        name=name,
        url=f"{RIVERSOFT_ORIGIN}/product/{match.group(1)}/",
        image_url=_image_url(tile),
        price=price,
        original_price=original if original is not None and original > price else None,
        available=_availability(tile),
        observed_at=observed_at,
    )


def _amount(tag: Tag | None) -> Decimal | None:
    if tag is None:
        return None
    # Only the element's own text: the currency is a nested <small>.
    text = "".join(
        str(child)
        for child in tag.children
        if isinstance(child, NavigableString) and not isinstance(child, Comment)
    ).strip()
    if not _PRICE_RE.fullmatch(text):
        return None
    return Decimal(text.replace(".", ""))


def _availability(tile: Tag) -> bool | None:
    tag = tile.select_one(".tile__stock")
    if tag is None:
        return None
    text = " ".join(tag.get_text().split())
    if text == RIVERSOFT_IN_STOCK:
        return True
    # Only a clearly negative label counts as out of stock; anything else,
    # such as an order-on-request label, is unknown and never a restock.
    return False if text.startswith("Нема") else None


def _image_url(tile: Tag) -> str | None:
    image = tile.select_one(".tile__img img[src]")
    if image is None:
        return None
    src = image.get("src")
    if not isinstance(src, str) or not src.startswith("/media/"):
        return None
    if "\\" in src or ".." in src or "?" in src or "#" in src or "//" in src:
        return None
    return f"{RIVERSOFT_ORIGIN}{src}"
