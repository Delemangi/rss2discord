"""Complete-category RiverSoft price and restock monitoring."""

from collections.abc import Callable
from dataclasses import replace
from typing import Protocol

from rss2discord.discord.message import WebhookMessage
from rss2discord.models import PriceSnapshot, SourceMetric
from rss2discord.price_amount import format_mkd
from rss2discord.providers.catalog_price_monitor import CatalogPriceMonitor
from rss2discord.providers.riversoft.bounds import (
    MAX_RIVERSOFT_PRODUCTS,
    RIVERSOFT_LABEL,
)
from rss2discord.providers.riversoft.models import RiverSoftProduct
from rss2discord.providers.riversoft.strategy import (
    RiverSoftStrategy,
    riversoft_metrics,
)
from rss2discord.retries import FetchRetryPolicy
from rss2discord.transports.price_monitor import price_direction


class RiverSoftCatalog(Protocol):
    def fetch_catalog(
        self,
        url: str,
        *,
        retry_policy: FetchRetryPolicy,
        is_shutdown_requested: Callable[[], bool],
    ) -> tuple[RiverSoftProduct, ...]: ...


class RiverSoftPriceMonitor(CatalogPriceMonitor[RiverSoftProduct]):
    """Compare listed selling prices and persist delivered changes."""

    provider = "riversoft"
    label = RIVERSOFT_LABEL
    empty_catalog_cause = "EmptyCatalog"
    positive_prices_only = True

    @property
    def snapshot_limit(self) -> int:
        return MAX_RIVERSOFT_PRODUCTS

    def _snapshot(self, product: RiverSoftProduct) -> PriceSnapshot:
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
        product: RiverSoftProduct,
        previous: PriceSnapshot,
        current: PriceSnapshot,
    ) -> WebhookMessage:
        base = RiverSoftStrategy().get_entry_data(product)
        return WebhookMessage(
            feed=self._feed,
            entry=replace(
                base,
                source_metrics=riversoft_metrics(
                    product,
                    SourceMetric("Price", current.formatted),
                    SourceMetric("Previous", previous.formatted, prior=True),
                ),
                price_direction=price_direction(previous, current),
            ),
            source_title=self._feed.name or RIVERSOFT_LABEL,
        )
