"""Parse Loging category URLs and the listing its pages embed as JSON."""

from __future__ import annotations

import json
import re
from datetime import datetime
from typing import Final
from urllib.parse import quote, urlencode, urlsplit

from bs4 import BeautifulSoup
from pydantic import ValidationError

from rss2discord.fetch_errors import FeedFetchError
from rss2discord.providers.loging.bounds import (
    LOGING_EXPECTED,
    LOGING_HOST,
    LOGING_IN_STOCK,
    LOGING_LABEL,
    LOGING_ORIGIN,
    MAX_LOGING_PAGE_SIZE,
)
from rss2discord.providers.loging.models import (
    LogingProduct,
    RawLogingListing,
    RawLogingProduct,
)

HTML_PARSER: Final = "html.parser"
_CATEGORY_PATH_RE: Final = re.compile(r"/(\d{1,7})/BrowseProducts")
_PRODUCT_PATH_RE: Final = re.compile(
    r"/\d{1,7}/\d{1,9}/\d{1,7}/ShowProduct/[^/?#\s\\]{1,300}",
)
_IMAGE_PATH_PREFIX: Final = "/Files/Write/Images/Products/"
_LISTING_STATE_KEY: Final = "seed.browseListing"


def validate_category_url(url: str) -> tuple[str, int]:
    """Return the canonical URL and ID of one Loging product category."""
    try:
        parsed = urlsplit(url)
        port = parsed.port
    except ValueError:
        raise FeedFetchError(LOGING_LABEL, "InvalidUrl") from None
    match = _CATEGORY_PATH_RE.fullmatch(parsed.path.removesuffix("/"))
    if (
        parsed.scheme != "https"
        or parsed.hostname not in {LOGING_HOST, LOGING_HOST.removeprefix("www.")}
        or port is not None
        or parsed.username is not None
        or parsed.password is not None
        or parsed.query
        or parsed.fragment
        or match is None
    ):
        raise FeedFetchError(LOGING_LABEL, "InvalidUrl")
    category_id = int(match.group(1))
    return f"{LOGING_ORIGIN}/{category_id}/BrowseProducts", category_id


def listing_page_url(root: str, page: int, *, sort: tuple[str, str]) -> str:
    key, direction = sort
    query: dict[str, str | int] = {"sort": key, "dir": direction}
    if page > 1:
        query["page"] = page
    return f"{root}?{urlencode(query)}"


def parse_listing(document: BeautifulSoup, *, category_id: int) -> RawLogingListing:
    """Return the category listing the server rendered into the page state."""
    script = document.select_one('script#ng-state[type="application/json"]')
    if script is None:
        raise FeedFetchError(LOGING_LABEL, "NotAListing")
    try:
        state = json.loads(script.get_text())
        seed = state[_LISTING_STATE_KEY]
        key = json.loads(seed["key"])
        listing = RawLogingListing.model_validate(seed["listing"])
    except KeyError, TypeError, ValueError, ValidationError:
        raise FeedFetchError(LOGING_LABEL, "InvalidResponse") from None
    # A category that no longer exists may render another listing.
    if not isinstance(key, dict) or key.get("categoryId") != category_id:
        raise FeedFetchError(LOGING_LABEL, "NotAListing")
    if listing.size > MAX_LOGING_PAGE_SIZE:
        raise FeedFetchError(LOGING_LABEL, "InvalidPaginator")
    return listing


def build_product(
    raw: RawLogingProduct,
    *,
    observed_at: datetime,
) -> LogingProduct | None:
    """Return a priced product, or None when it is not for sale."""
    if not raw.is_for_sale or raw.price is None or raw.price <= 0:
        return None
    if _PRODUCT_PATH_RE.fullmatch(raw.url) is None or ".." in raw.url:
        raise FeedFetchError(LOGING_LABEL, "InvalidProduct")
    name = " ".join(raw.title.split())
    if not name:
        raise FeedFetchError(LOGING_LABEL, "InvalidProduct")
    code = " ".join(raw.code.split()) if raw.code is not None else ""
    return LogingProduct(
        product_id=str(raw.id),
        name=name,
        url=f"{LOGING_ORIGIN}{quote(raw.url, safe='/')}",
        image_url=_image_url(raw.image_url),
        price=raw.price,
        available=_availability(raw.stock),
        sku=code or None,
        observed_at=observed_at,
    )


def _availability(stock: str | None) -> bool | None:
    if stock == LOGING_IN_STOCK:
        return True
    # "expected" means on order with a lead time; anything else is unknown.
    return False if stock == LOGING_EXPECTED else None


def _image_url(path: str | None) -> str | None:
    if path is None or not path.startswith(_IMAGE_PATH_PREFIX):
        return None
    if ".." in path or "\\" in path or "#" in path or "//" in path or " " in path:
        return None
    return f"{LOGING_ORIGIN}{path}"
