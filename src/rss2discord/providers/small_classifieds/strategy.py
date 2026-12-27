"""Newest-ad discovery for small Macedonian classifieds sites."""

import time
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Final, final, override
from urllib.parse import urlsplit

from rss2discord.fetch_errors import FeedFetchError
from rss2discord.models import EntryData, EntryId, SourceMetric
from rss2discord.providers.small_classifieds.sites import ClassifiedAd, ClassifiedsSite
from rss2discord.transports.base import ScraperStrategy
from rss2discord.transports.paced_scan import PacedScan, PacedScanLimits

MAX_CLASSIFIEDS_PAGE_BYTES: Final = 4 * 1024 * 1024
MAX_CLASSIFIEDS_SCAN_SECONDS: Final = 60.0
_OLDEST: Final = datetime.min.replace(tzinfo=UTC)


@final
class SmallClassifiedsStrategy(ScraperStrategy):
    """Read the first page of one category, which lists the newest ads."""

    seed_existing_on_first_fetch = True
    require_entries_for_initialization = True

    def __init__(
        self,
        site: ClassifiedsSite,
        is_shutdown_requested: Callable[[], bool] = lambda: False,
    ) -> None:
        self._site = site
        self._is_shutdown_requested = is_shutdown_requested

    @override
    def fetch_entries(self, url: str) -> tuple[list[ClassifiedAd], str]:
        label = self._site.label
        self._validate_url(url)
        limits = PacedScanLimits(
            label=label,
            max_seconds=MAX_CLASSIFIEDS_SCAN_SECONDS,
            max_bytes=MAX_CLASSIFIEDS_PAGE_BYTES,
            max_response_bytes=MAX_CLASSIFIEDS_PAGE_BYTES,
            accept="text/html",
        )
        content = PacedScan(limits, self._is_shutdown_requested, time.sleep).fetch(url)
        ads = {ad.ad_id: ad for ad in self._site.parse(content)}
        if not ads:
            raise FeedFetchError(label, "EmptyResponse")
        return sorted(ads.values(), key=lambda ad: ad.posted_at or _OLDEST), label

    @override
    def get_entry_id(self, entry: ClassifiedAd) -> EntryId:
        return EntryId(entry.ad_id)

    @override
    def get_entry_data(self, entry: ClassifiedAd) -> EntryData:
        return EntryData(
            title=entry.title,
            link=entry.url,
            description="",
            author="",
            timestamp=entry.posted_at.isoformat() if entry.posted_at else None,
            image_url=entry.image_url,
            categories=(entry.category,) if entry.category else (),
            source_metrics=tuple(
                SourceMetric(label, value)
                for label, value in (
                    ("Price", entry.price),
                    ("Location", entry.location),
                )
                if value
            ),
        )

    def _validate_url(self, url: str) -> None:
        try:
            parsed = urlsplit(url)
            port = parsed.port
        except ValueError:
            raise FeedFetchError(self._site.label, "InvalidUrl") from None
        if (
            parsed.scheme != "https"
            or parsed.hostname != self._site.host
            or port is not None
            or parsed.username is not None
            or parsed.password is not None
            or not parsed.path.startswith(self._site.path_prefix)
        ):
            raise FeedFetchError(self._site.label, "InvalidUrl")
