"""Parse Insomnia category URLs, listing totals and product cards."""

from __future__ import annotations

import re
from datetime import datetime
from decimal import Decimal
from typing import Final
from urllib.parse import SplitResult, urljoin, urlsplit

from bs4 import BeautifulSoup, Tag

from rss2discord.fetch_errors import FeedFetchError
from rss2discord.providers.insomnia.bounds import INSOMNIA_HOST, INSOMNIA_LABEL
from rss2discord.providers.insomnia.models import InsomniaProduct

HTML_PARSER: Final = "html.parser"
_CATEGORY_PATH_RE: Final = re.compile(r"/catalog/[A-Za-z0-9][A-Za-z0-9_-]{0,120}")
_PRODUCT_PATH_RE: Final = re.compile(r"/products/[A-Za-z0-9][A-Za-z0-9._-]{0,250}")
_PRODUCT_ID_RE: Final = re.compile(r"\d{1,12}")
_AMOUNT_RE: Final = re.compile(r"\d{1,3}(?: \d{3})*|\d{1,9}")
_DAYS_RE: Final = re.compile(r"(\d{1,3}\s*-\s*\d{1,3})\s*дена")


def validate_category_url(url: str) -> str:
    """Return the canonical URL of one credential-free Insomnia category."""
    parsed = _first_party(url)
    if parsed is None or parsed.query or parsed.fragment:
        raise FeedFetchError(INSOMNIA_LABEL, "InvalidUrl")
    path = parsed.path.removesuffix("/")
    if _CATEGORY_PATH_RE.fullmatch(path) is None:
        raise FeedFetchError(INSOMNIA_LABEL, "InvalidUrl")
    return f"https://{INSOMNIA_HOST}{path}"


def whole_category_url(root: str) -> str:
    return f"{root}/page-all"


def parse_total_products(document: BeautifulSoup) -> int | None:
    """Return the product count the category page states."""
    tag = document.select_one(".fn_products_total_num")
    text = _text(tag)
    return int(text) if re.fullmatch(r"\d{1,7}", text) else None


def parse_products(
    document: BeautifulSoup,
    *,
    observed_at: datetime,
) -> tuple[int, list[InsomniaProduct]]:
    """Return the card count and the cards that have a usable price."""
    cards = document.select("#fn_products_content .fn_product")
    products = [parse_product_card(card, observed_at=observed_at) for card in cards]
    return len(cards), [product for product in products if product is not None]


def parse_product_card(
    card: Tag,
    *,
    observed_at: datetime,
) -> InsomniaProduct | None:
    """Parse one card; None when it shows no usable price."""
    link = card.select_one("a.product__link[href]")
    name = _text(card.select_one(".product__name"))
    if link is None or not name:
        raise FeedFetchError(INSOMNIA_LABEL, "InvalidProduct")
    url = _product_url(link.get("href"))
    product_id = link.get("data-product")
    if (
        url is None
        or not isinstance(product_id, str)
        or _PRODUCT_ID_RE.fullmatch(product_id) is None
    ):
        raise FeedFetchError(INSOMNIA_LABEL, "InvalidProduct")
    price = _amount(card.select_one(".fn_price"))
    if price is None or price <= 0:
        return None
    original = _amount(card.select_one(".fn_old_price"))
    stock, available = _stock(card.select_one(".product__label--stock"))
    return InsomniaProduct(
        product_id=product_id,
        name=name,
        url=url,
        image_url=_image_url(card),
        price=price,
        original_price=original if original is not None and original > price else None,
        stock=stock,
        available=available,
        specifications="\n".join(
            text
            for item in card.select(".product__features__item")
            if (text := _text(item))
        ),
        observed_at=observed_at,
    )


def _text(tag: Tag | None) -> str:
    return "" if tag is None else " ".join(tag.get_text().split())


def _amount(tag: Tag | None) -> Decimal | None:
    """Read a space-grouped amount such as "204 990"."""
    text = _text(tag)
    if _AMOUNT_RE.fullmatch(text) is None:
        return None
    return Decimal(text.replace(" ", ""))


def _stock(label: Tag | None) -> tuple[str, bool]:
    """Return the stock text and whether the product can be bought."""
    classes = [] if label is None else label.get_attribute_list("class")
    if "product__label--in" in classes:
        return "In stock", True
    if "product__label--order" in classes:
        days = _DAYS_RE.search(_text(label))
        return (f"To order ({days[1]} days)" if days else "To order"), True
    return "Out of stock", False


def _product_url(href: object) -> str | None:
    if not isinstance(href, str):
        return None
    parsed = _first_party(urljoin(f"https://{INSOMNIA_HOST}/", href))
    if parsed is None or _PRODUCT_PATH_RE.fullmatch(parsed.path) is None:
        return None
    return f"https://{INSOMNIA_HOST}{parsed.path}"


def _image_url(card: Tag) -> str | None:
    """Return the first product photo; the theme's own pictures are skipped."""
    for image in card.select(".product__image img"):
        for attribute in ("src", "data-src"):
            source = image.get(attribute)
            if not isinstance(source, str):
                continue
            parsed = _first_party(source)
            if (
                parsed is not None
                and parsed.path.startswith("/files/")
                and ".." not in parsed.path
                and not parsed.query
                and not parsed.fragment
            ):
                return source
    return None


def _first_party(url: str) -> SplitResult | None:
    """Split a plain HTTPS URL of the shop; None for any other URL."""
    try:
        parsed = urlsplit(url)
        port = parsed.port
    except ValueError:
        return None
    if (
        parsed.scheme != "https"
        or (parsed.hostname or "").removeprefix("www.") != INSOMNIA_HOST
        or port is not None
        or parsed.username is not None
        or parsed.password is not None
    ):
        return None
    return parsed
