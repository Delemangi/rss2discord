"""Complete-category Loging price and restock monitoring."""

from collections.abc import Callable
from dataclasses import replace
from typing import Protocol

from rss2discord.discord.message import WebhookMessage
from rss2discord.models import PriceSnapshot, SourceMetric
from rss2discord.price_amount import format_mkd
from rss2discord.providers.catalog_price_monitor import CatalogPriceMonitor
from rss2discord.providers.loging.bounds import (
    LOGING_LABEL,
    MAX_LOGING_PRODUCTS,
)
from rss2discord.providers.loging.models import LogingProduct
from rss2discord.providers.loging.strategy import (
    LogingStrategy,
    loging_metrics,
)
from rss2discord.retries import FetchRetryPolicy
from rss2discord.transports.price_monitor import price_direction


class LogingCatalog(Protocol):
    def fetch_catalog(
        self,
        url: str,
        *,
        retry_policy: FetchRetryPolicy,
        is_shutdown_requested: Callable[[], bool],
    ) -> tuple[LogingProduct, ...]: ...


class LogingPriceMonitor(CatalogPriceMonitor[LogingProduct]):
    """Compare listed selling prices and persist delivered changes."""

    provider = "loging"
    label = LOGING_LABEL
    empty_catalog_cause = "EmptyCatalog"
    positive_prices_only = True

    @property
    def snapshot_limit(self) -> int:
        return MAX_LOGING_PRODUCTS

    def _snapshot(self, product: LogingProduct) -> PriceSnapshot:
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
        product: LogingProduct,
        previous: PriceSnapshot,
        current: PriceSnapshot,
    ) -> WebhookMessage:
        base = LogingStrategy().get_entry_data(product)
        return WebhookMessage(
            feed=self._feed,
            entry=replace(
                base,
                source_metrics=loging_metrics(
                    product,
                    SourceMetric("Price", current.formatted),
                    SourceMetric("Previous", previous.formatted, prior=True),
                ),
                price_direction=price_direction(previous, current),
            ),
            source_title=self._feed.name or LOGING_LABEL,
        )
