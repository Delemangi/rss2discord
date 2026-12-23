"""Gjirafa50 newest-product strategy."""

from collections import defaultdict, deque
from collections.abc import Callable
from typing import final, override

from rss2discord.models import EntryData, EntryId, SourceMetric
from rss2discord.providers.gjirafa50.catalog import (
    Gjirafa50CatalogClient,
)
from rss2discord.providers.gjirafa50.models import Gjirafa50Product
from rss2discord.providers.gjirafa50.parser import GJIRAFA50_LABEL
from rss2discord.transports.base import ScraperStrategy


@final
class Gjirafa50Strategy(ScraperStrategy):
    seed_existing_on_first_fetch: bool = True
    require_entries_for_initialization: bool = True

    def __init__(
        self,
        is_shutdown_requested: Callable[[], bool] = lambda: False,
    ) -> None:
        self._is_shutdown_requested = is_shutdown_requested
        # Newest IDs of the last two scans. Reading back to the older one lets a
        # product whose delivery failed be tried again.
        self._newest_ids: defaultdict[str, deque[int]] = defaultdict(
            lambda: deque(maxlen=2),
        )

    @override
    def restore_position(
        self,
        url: str,
        load_delivered_ids: Callable[[], set[str]],
    ) -> None:
        newest_ids = self._newest_ids[url]
        if newest_ids:
            return
        delivered = [int(entry_id) for entry_id in load_delivered_ids()]
        if delivered:
            newest_ids.append(max(delivered))

    @override
    def fetch_entries(self, url: str) -> tuple[list[Gjirafa50Product], str]:
        newest_ids = self._newest_ids[url]
        products = Gjirafa50CatalogClient().fetch_latest_products(
            url,
            is_shutdown_requested=self._is_shutdown_requested,
            newest_known_id=newest_ids[0] if newest_ids else None,
        )
        if products:
            newest_ids.append(max(product.id for product in products))
        return list(products), GJIRAFA50_LABEL

    @override
    def get_entry_id(self, entry: Gjirafa50Product) -> EntryId:
        return EntryId(str(entry.id))

    @override
    def get_entry_data(self, entry: Gjirafa50Product) -> EntryData:
        return EntryData(
            title=entry.title,
            link=entry.link,
            description="",
            author="",
            timestamp=entry.observed_at.isoformat(),
            image_url=entry.image_url,
            source_metrics=(SourceMetric("Price", entry.formatted_price),),
        )
