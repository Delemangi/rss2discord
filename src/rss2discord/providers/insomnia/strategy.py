"""Insomnia category product discovery."""

from collections.abc import Callable
from typing import final, override

from rss2discord.models import EntryData, EntryId, SourceMetric
from rss2discord.price_amount import discount_percentage, format_mkd
from rss2discord.providers.insomnia.bounds import INSOMNIA_LABEL
from rss2discord.providers.insomnia.catalog import InsomniaCatalogClient
from rss2discord.providers.insomnia.models import InsomniaProduct
from rss2discord.transports.base import ScraperStrategy


@final
class InsomniaStrategy(ScraperStrategy):
    """Discover new products of one Insomnia category."""

    # The category states its size, so an empty one, such as used computers
    # that all sold, is a valid starting point.
    seed_existing_on_first_fetch = True

    def __init__(
        self,
        is_shutdown_requested: Callable[[], bool] = lambda: False,
    ) -> None:
        self._is_shutdown_requested = is_shutdown_requested

    @override
    def fetch_entries(self, url: str) -> tuple[list[InsomniaProduct], str]:
        products = InsomniaCatalogClient().fetch_products(
            url,
            self._is_shutdown_requested,
        )
        # The listing has no date order, but newer products have higher IDs.
        return sorted(products, key=lambda item: int(item.product_id)), INSOMNIA_LABEL

    @override
    def get_entry_id(self, entry: InsomniaProduct) -> EntryId:
        return EntryId(entry.product_id)

    @override
    def get_entry_data(self, entry: InsomniaProduct) -> EntryData:
        return EntryData(
            title=entry.name,
            link=entry.url,
            description=entry.specifications,
            author="",
            timestamp=entry.observed_at.isoformat(),
            image_url=entry.image_url,
            source_metrics=insomnia_metrics(
                entry,
                SourceMetric("Price", format_mkd(entry.price)),
            ),
            discount_percentage=(
                discount_percentage(entry.original_price, entry.price)
                if entry.original_price is not None
                else None
            ),
        )


def insomnia_metrics(
    product: InsomniaProduct,
    *leading: SourceMetric,
) -> tuple[SourceMetric, ...]:
    """Return the leading price metrics followed by the product details."""
    metrics = list(leading)
    if product.original_price is not None:
        metrics.append(SourceMetric("Original", format_mkd(product.original_price)))
    metrics.append(SourceMetric("Stock", product.stock))
    return tuple(metrics)
