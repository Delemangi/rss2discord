"""eKupi category product strategy."""

from collections.abc import Callable
from typing import final, override

from rss2discord.models import EntryData, EntryId, SourceMetric
from rss2discord.price_amount import discount_percentage, format_mkd
from rss2discord.providers.ekupi.bounds import EKUPI_LABEL
from rss2discord.providers.ekupi.catalog import EkupiCatalogClient
from rss2discord.providers.ekupi.models import EkupiProduct
from rss2discord.transports.base import ScraperStrategy


@final
class EkupiStrategy(ScraperStrategy):
    """Discover products from the complete bounded configured category."""

    seed_existing_on_first_fetch = True
    require_entries_for_initialization = True

    def __init__(
        self,
        is_shutdown_requested: Callable[[], bool] = lambda: False,
    ) -> None:
        self._is_shutdown_requested = is_shutdown_requested

    @override
    def fetch_entries(self, url: str) -> tuple[list[EkupiProduct], str]:
        return (
            list(
                EkupiCatalogClient().fetch_latest_products(
                    url,
                    is_shutdown_requested=self._is_shutdown_requested,
                ),
            ),
            EKUPI_LABEL,
        )

    @override
    def get_entry_id(self, entry: EkupiProduct) -> EntryId:
        return EntryId(entry.product_id)

    @override
    def get_entry_data(self, entry: EkupiProduct) -> EntryData:
        return EntryData(
            title=entry.name,
            link=entry.url,
            description="",
            author="",
            timestamp=entry.observed_at.isoformat(),
            image_url=entry.image_url,
            source_metrics=ekupi_metrics(
                entry,
                SourceMetric("Price", format_mkd(entry.price)),
            ),
            discount_percentage=(
                discount_percentage(entry.original_price, entry.price)
                if entry.original_price is not None
                else None
            ),
        )


def ekupi_metrics(
    product: EkupiProduct,
    *leading: SourceMetric,
) -> tuple[SourceMetric, ...]:
    """Return the leading price metrics followed by the product details."""
    metrics = list(leading)
    if product.original_price is not None:
        metrics.append(SourceMetric("Original", format_mkd(product.original_price)))
    if product.brand:
        metrics.append(SourceMetric("Brand", product.brand))
    return tuple(metrics)
