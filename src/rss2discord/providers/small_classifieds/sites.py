"""Listing page parsers for Pazar5, SeProdava and Licitacija."""

import json
import re
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, time
from typing import Final
from urllib.parse import urljoin
from zoneinfo import ZoneInfo

from bs4 import BeautifulSoup, Tag

HTML_PARSER: Final = "html.parser"
LOCAL_TIMEZONE: Final = ZoneInfo("Europe/Skopje")
_PAZAR5_AD_RE: Final = re.compile(r"description\.php\?id=(\d{1,12})")
_LICITACIJA_AD_RE: Final = re.compile(r"/ads/details/(\d{1,12})")
_SEPRODAVA_AD_RE: Final = re.compile(r"/oglas/[^?#]+/(\d{1,12})")
_DATE_RE: Final = re.compile(r"\d{2}\.\d{2}\.\d{4}")


@dataclass(frozen=True, slots=True)
class ClassifiedAd:
    """One normalized ad from a listing page."""

    ad_id: str
    title: str
    url: str
    price: str
    location: str
    category: str
    posted_at: datetime | None
    image_url: str | None


@dataclass(frozen=True, slots=True)
class ClassifiedsSite:
    """One site's name, trusted host, listing path and page parser."""

    label: str
    host: str
    path_prefix: str
    parse: Callable[[bytes], list[ClassifiedAd]]


def parse_pazar5(content: bytes) -> list[ClassifiedAd]:
    ads: list[ClassifiedAd] = []
    for card in BeautifulSoup(content, HTML_PARSER).select(".listing-card"):
        link = card.select_one(".listing-title a[href]")
        match = _PAZAR5_AD_RE.fullmatch(_attribute(link, "href"))
        if link is None or match is None:
            continue
        # The title link ends with the ad number in its own element.
        title = _clean(" ".join(link.find_all(string=True, recursive=False)))
        if not title:
            continue
        details = [_text(node) for node in card.select(".meta-item span")]
        ads.append(
            ClassifiedAd(
                ad_id=match[1],
                title=title,
                url=urljoin("https://pazar5.mk/", match[0]),
                price=_text(card.select_one(".listing-price")),
                location=details[1] if len(details) > 1 else "",
                category=details[0] if details else "",
                posted_at=_local_time(
                    _text(card.select_one(".date-info span")),
                    "%H:%M %d.%m.%Y",
                ),
                image_url=_image_url(
                    "https://pazar5.mk/",
                    _attribute(card.select_one("img.gallery-image"), "src"),
                ),
            ),
        )
    return ads


def parse_seprodava(content: bytes) -> list[ClassifiedAd]:
    script = BeautifulSoup(content, HTML_PARSER).select_one("script#__NEXT_DATA__")
    if script is None:
        return []
    try:
        listings = json.loads(script.get_text())["props"]["pageProps"]["listings"]
    except KeyError, TypeError, ValueError:
        return []
    if not isinstance(listings, list):
        return []
    ads: list[ClassifiedAd] = []
    for listing in listings:
        if not isinstance(listing, dict):
            continue
        match = _SEPRODAVA_AD_RE.fullmatch(_string(listing, "listing_href"))
        title = _string(listing, "name")
        if match is None or not title:
            continue
        ads.append(
            ClassifiedAd(
                ad_id=match[1],
                title=title,
                url=urljoin("https://seprodava.mk/", match[0]),
                price=_string(listing, "priceLabel"),
                location=_string(listing, "locationName"),
                category="",
                posted_at=_local_time(
                    _string(listing, "dateLabel"),
                    "%d.%m.%Y %H:%M",
                ),
                image_url=_image_url(
                    "https://seprodava.mk/",
                    _string(listing, "featuredThumb"),
                ),
            ),
        )
    return ads


def parse_licitacija(content: bytes) -> list[ClassifiedAd]:
    ads: list[ClassifiedAd] = []
    for card in BeautifulSoup(content, HTML_PARSER).select(".ad-row-card"):
        link = card.select_one(".ad-row-card-title a[href]")
        match = _LICITACIJA_AD_RE.fullmatch(_attribute(link, "href"))
        title = _text(link)
        if match is None or not title:
            continue
        details = card.select_one(".ad-row-card-meta")
        date = _DATE_RE.search(_text(details))
        ads.append(
            ClassifiedAd(
                ad_id=match[1],
                title=title,
                url=urljoin("https://licitacija.mk/", match[0]),
                price=_text(card.select_one(".ad-row-card-price-section span")),
                location=_text(card.select_one(".ad-row-card-meta a")),
                category="",
                posted_at=_end_of_day(date[0]) if date is not None else None,
                image_url=_image_url(
                    "https://licitacija.mk/",
                    _attribute(card.select_one("img.ad-main-img"), "data-original-src"),
                ),
            ),
        )
    return ads


PAZAR5: Final = ClassifiedsSite("Pazar5", "pazar5.mk", "/list.php", parse_pazar5)
SEPRODAVA: Final = ClassifiedsSite(
    "SeProdava",
    "seprodava.mk",
    "/oglasi/kategorija/",
    parse_seprodava,
)
LICITACIJA: Final = ClassifiedsSite(
    "Licitacija",
    "licitacija.mk",
    "/ads/",
    parse_licitacija,
)


def _end_of_day(value: str) -> datetime | None:
    """Date an ad as late as its day allows, since the site hides the time."""
    day = _local_time(value, "%d.%m.%Y")
    if day is None:
        return None
    end = datetime.combine(day.date(), time.max, LOCAL_TIMEZONE)
    return min(end, datetime.now(UTC))


def _local_time(value: str, pattern: str) -> datetime | None:
    try:
        parsed = datetime.strptime(value, pattern)  # noqa: DTZ007 - set below
    except ValueError:
        return None
    return parsed.replace(tzinfo=LOCAL_TIMEZONE)


def _image_url(base_url: str, value: str) -> str | None:
    if not value:
        return None
    try:
        url = urljoin(base_url, value)
    except ValueError:
        return None
    return url if url.startswith("https://") else None


def _string(listing: dict[str, object], key: str) -> str:
    value = listing.get(key)
    return _clean(value) if isinstance(value, str) else ""


def _attribute(node: Tag | None, name: str) -> str:
    value = node.get(name) if node is not None else None
    return value.strip() if isinstance(value, str) else ""


def _text(node: Tag | None) -> str:
    return _clean(node.get_text(" ")) if node is not None else ""


def _clean(value: str) -> str:
    return " ".join(value.split())
