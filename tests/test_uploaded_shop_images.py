"""Shops whose thumbnails rss2discord uploads because Discord cannot fetch them."""

from dataclasses import dataclass

import pytest

from rss2discord.configuration import FeedConfig
from rss2discord.discord.components import build_components_v2_payload
from rss2discord.discord.image_urls import (
    canonical_product_image_url,
    image_source_for,
)
from rss2discord.discord.images import DownloadedImage
from rss2discord.discord.message import WebhookMessage, prepare_delivery
from rss2discord.models import EntryData

GALERIJA_IMAGE = (
    "https://galerija.com.mk/wp-content/uploads/2025/05/NSW-Nintendo-Switch-Sports.jpg"
)
OGLASNIK_IMAGE = "https://forum.it.mk/data/attachments/166/166126-4b42e07a04d50cee30eb3b6b0f297955.jpg"
IMAGE = DownloadedImage(
    filename="product-image.jpg",
    content_type="image/jpeg",
    content=b"\xff\xd8\xffimage-bytes",
)


@dataclass(frozen=True, slots=True)
class RecordingDownloader:
    calls: list[str]

    def download(self, url: str) -> DownloadedImage:
        self.calls.append(url)
        return IMAGE


@pytest.mark.parametrize(
    ("strategy", "url", "expected"),
    [
        ("woocommerce", "https://galerija.com.mk/", "galerija"),
        ("woocommerce", "https://www.galerija.com.mk/shop/", "galerija"),
        ("itmk_oglasnik", "https://forum.it.mk/oglasnik/", "itmk_forum"),
        ("ddstore", "https://ddstore.mk/", "ddstore"),
        ("woocommerce", "https://smartshop.mk/product-category/tv/", "smartshop"),
        ("laptop_mk", "https://laptop.mk/laptops", "laptop_mk"),
        ("rss", "https://jobs.com.mk/oglas/feed/", "jobs_com_mk"),
        ("woocommerce", "https://setra.mk/", None),
        ("woocommerce", "https://galerija.com.mk.example.test/", None),
        ("rss", "https://galerija.com.mk/feed/", None),
    ],
)
def test_image_source_for_feed(
    strategy: str,
    url: str,
    expected: str | None,
) -> None:
    # A news feed on a shop's host is not a shop feed, so it never uploads.
    assert image_source_for(strategy, url) == expected


@pytest.mark.parametrize(
    ("url", "source", "allowed"),
    [
        (GALERIJA_IMAGE, "galerija", True),
        ("https://galerija.com.mk/wp-admin/x.jpg", "galerija", False),
        ("https://evil.example/wp-content/uploads/x.jpg", "galerija", False),
        (OGLASNIK_IMAGE, "itmk_forum", True),
        ("https://smartshop.mk/wp-content/uploads/2026/12/a.png", "smartshop", True),
        ("https://laptop.mk/image/cache/catalog/a-200x160.Jpeg", "laptop_mk", True),
        ("https://jobs.com.mk/wp-content/uploads/a.png", "jobs_com_mk", True),
        ("https://forum.it.mk/members/1/avatar.jpg", "itmk_forum", False),
    ],
)
def test_upload_policy_only_allows_the_shops_own_image_paths(
    url: str,
    source: str,
    *,
    allowed: bool,
) -> None:
    assert (canonical_product_image_url(url, source) is not None) is allowed  # type: ignore[arg-type]


@pytest.mark.parametrize(
    ("strategy", "feed_url", "image_url"),
    [
        ("woocommerce", "https://galerija.com.mk/", GALERIJA_IMAGE),
        ("itmk_oglasnik", "https://forum.it.mk/oglasnik/", OGLASNIK_IMAGE),
    ],
)
def test_delivery_uploads_the_thumbnail(
    strategy: str,
    feed_url: str,
    image_url: str,
) -> None:
    # Given
    downloader = RecordingDownloader([])
    message = WebhookMessage(
        feed=FeedConfig(
            id="shop",
            url=feed_url,
            webhook="https://discord.test/api/webhooks/id/token",
            strategy=strategy,  # type: ignore[arg-type]
        ),
        entry=EntryData(
            title="Product",
            link=f"{feed_url}product/",
            description="",
            author="",
            timestamp=None,
            image_url=image_url,
        ),
        source_title="Shop",
    )

    # When
    delivery = prepare_delivery(message, downloader, lambda _: True)

    # Then
    assert downloader.calls == [image_url]
    assert delivery.request.image == IMAGE
    assert image_url not in str(delivery.request.payload)


def test_a_picture_nobody_can_load_leaves_no_empty_box() -> None:
    entry = EntryData(
        title="Drive",
        link="https://all4net.mk/product/drive/",
        description="",
        author="",
        timestamp=None,
        image_url="https://all4net.mk/wp-content/uploads/drive.jpg",
    )
    feed = FeedConfig(
        id="shop",
        url="https://all4net.mk/",
        webhook="https://discord.test/api/webhooks/id/token",
        strategy="woocommerce",
    )

    payload = build_components_v2_payload(feed, entry, "Shop")

    assert "drive.jpg" not in str(payload)
