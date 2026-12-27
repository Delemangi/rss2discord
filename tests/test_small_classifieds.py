import json
from datetime import UTC, datetime

import pytest

from rss2discord.fetch_errors import FeedFetchError
from rss2discord.models import SourceMetric
from rss2discord.providers.small_classifieds.sites import (
    LICITACIJA,
    PAZAR5,
    SEPRODAVA,
    ClassifiedsSite,
)
from rss2discord.providers.small_classifieds.strategy import SmallClassifiedsStrategy
from rss2discord.transports import paced_scan

PAZAR5_URL = "https://pazar5.mk/list.php?kategorii=x"
SEPRODAVA_URL = "https://seprodava.mk/oglasi/kategorija/elektronika"
LICITACIJA_URL = "https://licitacija.mk/ads/elektronika"


def pazar5_card(ad_id: int, title: str, posted: str) -> str:
    return f"""<div class="listing-card"><img class="gallery-image" src="img/{ad_id}.jpg">
    <h3 class="listing-title"><a href="description.php?id={ad_id}"> {title}
      <span>(ID: {ad_id})</span></a></h3>
    <div class="listing-price"> 9.200 MKD </div>
    <div class="meta-item"><span>Компјутери</span></div>
    <div class="meta-item"><span>Скопје</span></div>
    <div class="date-info"><span>{posted}</span></div></div>"""


def seprodava_page(*listings: object) -> str:
    data = json.dumps({"props": {"pageProps": {"listings": listings}}})
    return f'<script id="__NEXT_DATA__" type="application/json">{data}</script>'


def seprodava_listing(**changes: object) -> dict[str, object]:
    return {
        "name": "RTX 5090",
        "listing_href": "/oglas/elektronika/aksesoari/rtx-5090/7131",
        "priceLabel": "€ 4.000",
        "locationName": "Центар, Скопје",
        "dateLabel": "23.12.2026 14:06",
        "featuredThumb": "https://media.seprodava.mk/a.webp",
        **changes,
    }


def licitacija_card(posted: str) -> str:
    return f"""<div class="ad-row-card">
    <img class="ad-main-img" data-original-src="https://img.licitacija.mk/a.jpg">
    <h5 class="ad-row-card-title"><a href="/ads/details/54278">RTX 5090</a></h5>
    <div class="ad-row-card-price-section"><span>900 EUR</span></div>
    <p class="ad-row-card-meta"><a href="/ads?locationId=1">Виница</a>
      <span>{posted}</span></p></div>"""


def serve(monkeypatch: pytest.MonkeyPatch, document: str) -> None:
    monkeypatch.setattr(
        paced_scan.PacedScan,
        "fetch",
        lambda _scan, _url: document.encode(),
    )


def test_pazar5_reads_ads_oldest_first(monkeypatch: pytest.MonkeyPatch) -> None:
    serve(
        monkeypatch,
        pazar5_card(2, "Desktop Pc", "07:18 27.12.2026")
        + pazar5_card(1, "Laptop", "10:00 26.12.2026"),
    )
    strategy = SmallClassifiedsStrategy(PAZAR5)

    entries, label = strategy.fetch_entries(PAZAR5_URL)

    assert label == "Pazar5"
    assert [strategy.get_entry_id(entry) for entry in entries] == ["1", "2"]
    data = strategy.get_entry_data(entries[1])
    assert data.title == "Desktop Pc"
    assert data.link == "https://pazar5.mk/description.php?id=2"
    assert data.timestamp == "2026-12-27T07:18:00+01:00"
    assert data.image_url == "https://pazar5.mk/img/2.jpg"
    assert data.categories == ("Компјутери",)
    assert data.source_metrics == (
        SourceMetric("Price", "9.200 MKD"),
        SourceMetric("Location", "Скопје"),
    )


def test_seprodava_reads_the_embedded_listings(monkeypatch: pytest.MonkeyPatch) -> None:
    serve(
        monkeypatch,
        seprodava_page(
            seprodava_listing(),
            seprodava_listing(name=""),
            seprodava_listing(listing_href="https://evil.example/oglas/a/1"),
            "unexpected",
        ),
    )
    strategy = SmallClassifiedsStrategy(SEPRODAVA)

    entries, _ = strategy.fetch_entries(SEPRODAVA_URL)

    assert len(entries) == 1
    data = strategy.get_entry_data(entries[0])
    assert data.link == (
        "https://seprodava.mk/oglas/elektronika/aksesoari/rtx-5090/7131"
    )
    assert data.timestamp == "2026-12-23T14:06:00+01:00"
    assert data.source_metrics[0] == SourceMetric("Price", "€ 4.000")


def test_licitacija_dates_an_ad_at_the_end_of_its_day(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    serve(monkeypatch, licitacija_card("14.12.2025"))
    strategy = SmallClassifiedsStrategy(LICITACIJA)

    entries, _ = strategy.fetch_entries(LICITACIJA_URL)

    data = strategy.get_entry_data(entries[0])
    assert data.link == "https://licitacija.mk/ads/details/54278"
    assert data.image_url == "https://img.licitacija.mk/a.jpg"
    assert data.timestamp == "2025-12-14T23:59:59.999999+01:00"
    assert data.source_metrics == (
        SourceMetric("Price", "900 EUR"),
        SourceMetric("Location", "Виница"),
    )


def test_licitacija_never_dates_an_ad_in_the_future(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    serve(monkeypatch, licitacija_card("01.01.2999"))

    entries, _ = SmallClassifiedsStrategy(LICITACIJA).fetch_entries(LICITACIJA_URL)

    assert entries[0].posted_at is not None
    assert entries[0].posted_at <= datetime.now(UTC)


@pytest.mark.parametrize(
    ("site", "url"),
    [
        (PAZAR5, PAZAR5_URL),
        (SEPRODAVA, SEPRODAVA_URL),
        (LICITACIJA, LICITACIJA_URL),
    ],
)
def test_a_page_without_ads_is_an_error(
    monkeypatch: pytest.MonkeyPatch,
    site: ClassifiedsSite,
    url: str,
) -> None:
    serve(monkeypatch, "<html></html>")
    strategy = SmallClassifiedsStrategy(site)

    with pytest.raises(FeedFetchError, match="EmptyResponse"):
        strategy.fetch_entries(url)


@pytest.mark.parametrize(
    "url",
    [
        "http://licitacija.mk/ads/elektronika",
        "https://evil.example/ads/elektronika",
        "https://licitacija.mk:8443/ads/elektronika",
        "https://user@licitacija.mk/ads/elektronika",
        "https://licitacija.mk/user/profile",
    ],
)
def test_other_urls_are_rejected(url: str) -> None:
    strategy = SmallClassifiedsStrategy(LICITACIJA)

    with pytest.raises(FeedFetchError, match="InvalidUrl"):
        strategy.fetch_entries(url)
