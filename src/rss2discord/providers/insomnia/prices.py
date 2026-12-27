"""Complete-category Insomnia price monitoring."""

from collections.abc import Callable
from dataclasses import replace
from typing import Protocol

from rss2discord.discord.message import WebhookMessage
from rss2discord.models import PriceSnapshot, SourceMetric
from rss2discord.price_amount import format_mkd
from rss2discord.providers.catalog_price_monitor import CatalogPriceMonitor
from rss2discord.providers.insomnia.bounds import (
    INSOMNIA_LABEL,
    MAX_INSOMNIA_PRODUCTS,
)
from rss2discord.providers.insomnia.models import InsomniaProduct
from rss2discord.providers.insomnia.strategy import (
    InsomniaStrategy,
    insomnia_metrics,
)
from rss2discord.retries import FetchRetryPolicy
from rss2discord.transports.price_monitor import price_direction


class InsomniaCatalog(Protocol):
    def fetch_catalog(
        self,
        url: str,
        *,
        retry_policy: FetchRetryPolicy,
        is_shutdown_requested: Callable[[], bool],
    ) -> tuple[InsomniaProduct, ...]: ...


class InsomniaPriceMonitor(CatalogPriceMonitor[InsomniaProduct]):
    """Compare listed selling prices and persist delivered changes."""

    provider = "insomnia"
    label = INSOMNIA_LABEL

    @property
    def snapshot_limit(self) -> int:
        return MAX_INSOMNIA_PRODUCTS

    def _snapshot(self, product: InsomniaProduct) -> PriceSnapshot:
        return PriceSnapshot(
            feed_id=self._feed.id,
            product_id=product.product_id,
            amount=product.price,
            formatted=format_mkd(product.price),
            currency="MKD",
            available=product.available,
        )

    def _message_for(
        self,
        product: InsomniaProduct,
        previous: PriceSnapshot,
        current: PriceSnapshot,
    ) -> WebhookMessage:
        return WebhookMessage(
            feed=self._feed,
            entry=replace(
                InsomniaStrategy().get_entry_data(product),
                source_metrics=insomnia_metrics(
                    product,
                    SourceMetric("Price", current.formatted),
                    SourceMetric("Previous", previous.formatted, prior=True),
                ),
                price_direction=price_direction(previous, current),
            ),
            source_title=self._feed.name or self.label,
        )
