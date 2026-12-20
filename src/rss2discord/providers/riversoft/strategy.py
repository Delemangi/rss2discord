"""RiverSoft category product discovery."""

from collections.abc import Callable
from typing import final, override

from rss2discord.models import EntryData, EntryId, SourceMetric
from rss2discord.price_amount import discount_percentage, format_mkd
from rss2discord.providers.riversoft.bounds import RIVERSOFT_LABEL
from rss2discord.providers.riversoft.catalog import RiverSoftCatalogClient
from rss2discord.providers.riversoft.models import RiverSoftProduct
from rss2discord.transports.base import ScraperStrategy


@final
class RiverSoftStrategy(ScraperStrategy):
    """Discover the newest products of one RiverSoft category."""

    seed_existing_on_first_fetch = True
    require_entries_for_initialization = True

    def __init__(
        self,
        is_shutdown_requested: Callable[[], bool] = lambda: False,
    ) -> None:
        self._is_shutdown_requested = is_shutdown_requested

    @override
    def fetch_entries(self, url: str) -> tuple[list[RiverSoftProduct], str]:
        products = RiverSoftCatalogClient().fetch_latest_products(
            url,
            self._is_shutdown_requested,
        )
        # The listing is newest first; deliver the oldest new product first.
        return list(reversed(products)), RIVERSOFT_LABEL

    @override
    def get_entry_id(self, entry: RiverSoftProduct) -> EntryId:
        return EntryId(entry.product_id)

    @override
    def get_entry_data(self, entry: RiverSoftProduct) -> EntryData:
        return EntryData(
            title=entry.name,
            link=entry.url,
            description="",
            author="",
            timestamp=entry.observed_at.isoformat(),
            image_url=entry.image_url,
            source_metrics=riversoft_metrics(
                entry,
                SourceMetric("Price", format_mkd(entry.price)),
            ),
            discount_percentage=(
                discount_percentage(entry.original_price, entry.price)
                if entry.original_price is not None
                else None
            ),
        )


def riversoft_metrics(
    product: RiverSoftProduct,
    *leading: SourceMetric,
) -> tuple[SourceMetric, ...]:
    """Return the leading price metrics followed by the product details."""
    metrics = list(leading)
    if product.original_price is not None:
        metrics.append(SourceMetric("Original", format_mkd(product.original_price)))
    if product.available is not None:
        metrics.append(
            SourceMetric("Stock", "In stock" if product.available else "Out of stock"),
        )
    return tuple(metrics)
