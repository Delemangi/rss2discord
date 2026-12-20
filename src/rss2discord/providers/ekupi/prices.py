"""Complete-category eKupi selling-price monitoring."""

from collections.abc import Callable
from dataclasses import replace
from typing import Protocol

from rss2discord.discord.message import WebhookMessage
from rss2discord.models import PriceSnapshot, SourceMetric
from rss2discord.price_amount import format_mkd
from rss2discord.providers.catalog_price_monitor import CatalogPriceMonitor
from rss2discord.providers.ekupi.bounds import EKUPI_LABEL, MAX_EKUPI_RETAINED_SNAPSHOTS
from rss2discord.providers.ekupi.models import EkupiProduct
from rss2discord.providers.ekupi.strategy import EkupiStrategy, ekupi_metrics
from rss2discord.retries import FetchRetryPolicy
from rss2discord.transports.price_monitor import price_direction


class EkupiCatalog(Protocol):
    def fetch_catalog(
        self,
        url: str,
        *,
        retry_policy: FetchRetryPolicy,
        is_shutdown_requested: Callable[[], bool],
    ) -> tuple[EkupiProduct, ...]: ...


class EkupiPriceMonitor(CatalogPriceMonitor[EkupiProduct]):
    """Compare listed selling prices and persist delivered changes."""

    provider = "ekupi"
    label = EKUPI_LABEL
    empty_catalog_cause = "EmptyCatalog"

    @property
    def snapshot_limit(self) -> int:
        return MAX_EKUPI_RETAINED_SNAPSHOTS

    def _snapshot(self, product: EkupiProduct) -> PriceSnapshot:
        return PriceSnapshot(
            self._feed.id,
            product.product_id,
            product.price,
            format_mkd(product.price),
            "MKD",
        )

    def _message_for(
        self,
        product: EkupiProduct,
        previous: PriceSnapshot,
        current: PriceSnapshot,
    ) -> WebhookMessage:
        base = EkupiStrategy().get_entry_data(product)
        return WebhookMessage(
            feed=self._feed,
            entry=replace(
                base,
                source_metrics=ekupi_metrics(
                    product,
                    SourceMetric("Price", current.formatted),
                    SourceMetric("Previous", previous.formatted, prior=True),
                ),
                price_direction=price_direction(previous, current),
            ),
            source_title=self._feed.name or EKUPI_LABEL,
        )
