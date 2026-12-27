"""Complete-category Laptop.mk price and restock monitoring."""

from collections.abc import Callable
from dataclasses import replace
from typing import Protocol

from rss2discord.discord.message import WebhookMessage
from rss2discord.models import PriceSnapshot, SourceMetric
from rss2discord.price_amount import format_mkd
from rss2discord.providers.catalog_price_monitor import CatalogPriceMonitor
from rss2discord.providers.laptop_mk.bounds import (
    COMPUTER_MK_LABEL,
    LAPTOP_MK_LABEL,
    MAX_LAPTOP_MK_PRODUCTS,
)
from rss2discord.providers.laptop_mk.models import LaptopMkProduct
from rss2discord.providers.laptop_mk.strategy import (
    LaptopMkStrategy,
    laptop_mk_metrics,
)
from rss2discord.retries import FetchRetryPolicy
from rss2discord.transports.price_monitor import price_direction


class LaptopMkCatalog(Protocol):
    def fetch_catalog(
        self,
        url: str,
        *,
        retry_policy: FetchRetryPolicy,
        is_shutdown_requested: Callable[[], bool],
    ) -> tuple[LaptopMkProduct, ...]: ...


class LaptopMkPriceMonitor(CatalogPriceMonitor[LaptopMkProduct]):
    """Compare listed selling prices and persist delivered changes."""

    provider = "laptop_mk"
    label = LAPTOP_MK_LABEL
    empty_catalog_cause = "EmptyCatalog"
    positive_prices_only = True

    @property
    def snapshot_limit(self) -> int:
        return MAX_LAPTOP_MK_PRODUCTS

    def _snapshot(self, product: LaptopMkProduct) -> PriceSnapshot:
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
        product: LaptopMkProduct,
        previous: PriceSnapshot,
        current: PriceSnapshot,
    ) -> WebhookMessage:
        base = LaptopMkStrategy().get_entry_data(product)
        return WebhookMessage(
            feed=self._feed,
            entry=replace(
                base,
                source_metrics=laptop_mk_metrics(
                    product,
                    SourceMetric("Price", current.formatted),
                    SourceMetric("Previous", previous.formatted, prior=True),
                ),
                price_direction=price_direction(previous, current),
            ),
            source_title=self._feed.name or self.label,
        )


class ComputerMkPriceMonitor(LaptopMkPriceMonitor):
    """Monitor the sister shop, which runs the same storefront."""

    provider = "computer_mk"
    label = COMPUTER_MK_LABEL
