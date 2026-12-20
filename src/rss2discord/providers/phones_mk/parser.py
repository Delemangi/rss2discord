"""Parse Phones.mk listing URLs, pagination and model cards."""

from __future__ import annotations

import re
from datetime import datetime
from decimal import Decimal
from typing import Final
from urllib.parse import parse_qsl, quote, urlencode, urlsplit

from bs4 import BeautifulSoup, Tag

from rss2discord.fetch_errors import FeedFetchError
from rss2discord.providers.phones_mk.bounds import (
    PHONES_MK_DEVICE_TYPES,
    PHONES_MK_HOST,
    PHONES_MK_IMAGE_HOST,
    PHONES_MK_LABEL,
    PHONES_MK_ORIGIN,
)
from rss2discord.providers.phones_mk.models import PhonesMkModel

HTML_PARSER: Final = "html.parser"
# Slugs mirror model names, so they can hold parentheses, "+" or even a
# non-breaking space; only ASCII controls, spaces and URL delimiters are refused.
_MODEL_PATH_RE: Final = re.compile(r"/(\d{1,12})/([^/?#%\\\x00-\x20\x7f]{1,200})/")
_PRICE_RE: Final = re.compile(r"\d{1,3}(?:\.\d{3})*|\d{1,9}")
_OFFERS_RE: Final = re.compile(r"(\d{1,6})\s+понуд[аи]")
_PAGE_RE: Final = re.compile(r"[?&]page=(\d{1,4})(?:&|$)")


def validate_listing_url(url: str) -> str | None:
    """Return the configured device type, or None for the phone listing."""
    try:
        parsed = urlsplit(url)
        port = parsed.port
        query = parse_qsl(parsed.query, keep_blank_values=True, strict_parsing=False)
    except ValueError:
        raise FeedFetchError(PHONES_MK_LABEL, "InvalidUrl") from None
    device_types = [value for key, value in query if key == "device_type"]
    if (
        parsed.scheme != "https"
        or parsed.hostname not in {PHONES_MK_HOST, f"www.{PHONES_MK_HOST}"}
        or port is not None
        or parsed.username is not None
        or parsed.password is not None
        or parsed.path not in {"", "/"}
        or parsed.fragment
        or len(query) != len(device_types)
        or len(device_types) > 1
        or (device_types and device_types[0] not in PHONES_MK_DEVICE_TYPES)
    ):
        raise FeedFetchError(PHONES_MK_LABEL, "InvalidUrl")
    return device_types[0] if device_types else None


def listing_page_url(device_type: str | None, page: int, *, sort: str | None) -> str:
    query: dict[str, str | int] = {}
    if device_type is not None:
        query["device_type"] = device_type
    if sort is not None:
        query["sort"] = sort
    if page > 1:
        query["page"] = page
    return f"{PHONES_MK_ORIGIN}/" + (f"?{urlencode(query)}" if query else "")


def parse_last_page(document: BeautifulSoup) -> int:
    """Return the highest page the pagination links to; 1 without links."""
    last = 1
    for link in document.select("a[href]"):
        href = link.get("href")
        match = _PAGE_RE.search(href) if isinstance(href, str) else None
        if match is not None:
            last = max(last, int(match.group(1)))
    return last


def parse_models(
    document: BeautifulSoup,
    *,
    observed_at: datetime,
) -> tuple[int, list[PhonesMkModel]]:
    """Return the card count and the cards that have a usable lowest price."""
    cards = document.select("a.product-link")
    models = [parse_model_card(card, observed_at=observed_at) for card in cards]
    return len(cards), [model for model in models if model is not None]


def parse_model_card(card: Tag, *, observed_at: datetime) -> PhonesMkModel | None:
    """Parse one model card; None when it shows no usable price."""
    href = card.get("href")
    match = _MODEL_PATH_RE.fullmatch(href) if isinstance(href, str) else None
    name = _text(card, ".product-name")
    if match is None or match.group(2) in {".", ".."} or not name:
        raise FeedFetchError(PHONES_MK_LABEL, "InvalidModel")
    price = _price(card)
    if price is None or price <= 0:
        return None
    return PhonesMkModel(
        model_id=match.group(1),
        name=name,
        url=f"{PHONES_MK_ORIGIN}/{match.group(1)}/{quote(match.group(2), safe='()')}/",
        image_url=_image_url(card),
        price=price,
        offers=_offers(card),
        observed_at=observed_at,
    )


def _price(card: Tag) -> Decimal | None:
    text = _text(card, ".product-price")
    if not _PRICE_RE.fullmatch(text):
        return None
    return Decimal(text.replace(".", ""))


def _offers(card: Tag) -> int:
    match = _OFFERS_RE.fullmatch(_text(card, ".product-offers"))
    return int(match.group(1)) if match else 0


def _text(card: Tag, selector: str) -> str:
    """Return the whitespace-normalized text of a child, or "" without one."""
    tag = card.select_one(selector)
    if tag is None:
        return ""
    return " ".join(tag.get_text().split())


def _image_url(card: Tag) -> str | None:
    image = card.select_one("img.product-image")
    src = image.get("src") if image is not None else None
    if not isinstance(src, str):
        return None
    try:
        parsed = urlsplit(src)
        port = parsed.port
    except ValueError:
        return None
    if (
        parsed.scheme != "https"
        or parsed.hostname != PHONES_MK_IMAGE_HOST
        or port is not None
        or parsed.username is not None
        or parsed.password is not None
        or parsed.query
        or parsed.fragment
        or ".." in parsed.path
        or "\\" in parsed.path
    ):
        return None
    return src
