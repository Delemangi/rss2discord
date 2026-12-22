"""Loging category product discovery."""

from collections.abc import Callable
from typing import final, override

from rss2discord.models import EntryData, EntryId, SourceMetric
from rss2discord.price_amount import format_mkd
from rss2discord.providers.loging.bounds import LOGING_LABEL
from rss2discord.providers.loging.catalog import LogingCatalogClient
from rss2discord.providers.loging.models import LogingProduct
from rss2discord.transports.base import ScraperStrategy


@final
class LogingStrategy(ScraperStrategy):
    """Discover the newest products of one Loging category."""

    # A category's newest page can hold only products without a price. That is a
    # complete first scan too, so the first product for sale is announced.
    seed_existing_on_first_fetch = True

    def __init__(
        self,
        is_shutdown_requested: Callable[[], bool] = lambda: False,
    ) -> None:
        self._is_shutdown_requested = is_shutdown_requested

    @override
    def fetch_entries(self, url: str) -> tuple[list[LogingProduct], str]:
        products = LogingCatalogClient().fetch_latest_products(
            url,
            self._is_shutdown_requested,
        )
        # The listing is newest first; deliver the oldest new product first.
        return list(reversed(products)), LOGING_LABEL

    @override
    def get_entry_id(self, entry: LogingProduct) -> EntryId:
        return EntryId(entry.product_id)

    @override
    def get_entry_data(self, entry: LogingProduct) -> EntryData:
        return EntryData(
            title=entry.name,
            link=entry.url,
            description="",
            author="",
            timestamp=entry.observed_at.isoformat(),
            image_url=entry.image_url,
            source_metrics=loging_metrics(
                entry,
                SourceMetric("Price", format_mkd(entry.price)),
            ),
        )


def loging_metrics(
    product: LogingProduct,
    *leading: SourceMetric,
) -> tuple[SourceMetric, ...]:
    """Return the leading price metrics followed by the product details."""
    metrics = list(leading)
    if product.available is not None:
        metrics.append(
            SourceMetric("Stock", "In stock" if product.available else "On order"),
        )
    if product.sku is not None:
        metrics.append(SourceMetric("SKU", product.sku))
    return tuple(metrics)
