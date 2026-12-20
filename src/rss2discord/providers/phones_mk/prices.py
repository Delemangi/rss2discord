"""Lowest-offer price monitoring across the shops Phones.mk compares."""

from collections.abc import Callable
from dataclasses import replace
from typing import Protocol

from rss2discord.discord.message import WebhookMessage
from rss2discord.models import PriceSnapshot, SourceMetric
from rss2discord.price_amount import format_mkd
from rss2discord.providers.catalog_price_monitor import CatalogPriceMonitor
from rss2discord.providers.phones_mk.bounds import (
    MAX_PHONES_MK_RETAINED_SNAPSHOTS,
    PHONES_MK_LABEL,
)
from rss2discord.providers.phones_mk.models import PhonesMkModel
from rss2discord.providers.phones_mk.strategy import (
    PhonesMkStrategy,
    phones_mk_metrics,
)
from rss2discord.retries import FetchRetryPolicy
from rss2discord.transports.price_monitor import price_direction


class PhonesMkCatalog(Protocol):
    def fetch_catalog(
        self,
        url: str,
        *,
        retry_policy: FetchRetryPolicy,
        is_shutdown_requested: Callable[[], bool],
    ) -> tuple[PhonesMkModel, ...]: ...


class PhonesMkPriceMonitor(CatalogPriceMonitor[PhonesMkModel]):
    """Alert when a model's cheapest offer in any shop changes."""

    provider = "phones_mk"
    label = PHONES_MK_LABEL
    empty_catalog_cause = "EmptyCatalog"
    positive_prices_only = True

    @property
    def snapshot_limit(self) -> int:
        return MAX_PHONES_MK_RETAINED_SNAPSHOTS

    def _snapshot(self, product: PhonesMkModel) -> PriceSnapshot:
        return PriceSnapshot(
            self._feed.id,
            product.model_id,
            product.price,
            format_mkd(product.price),
            "MKD",
        )

    def _message_for(
        self,
        product: PhonesMkModel,
        previous: PriceSnapshot,
        current: PriceSnapshot,
    ) -> WebhookMessage:
        base = PhonesMkStrategy().get_entry_data(product)
        return WebhookMessage(
            feed=self._feed,
            entry=replace(
                base,
                source_metrics=phones_mk_metrics(
                    product,
                    SourceMetric("Lowest", current.formatted),
                    SourceMetric("Previous", previous.formatted, prior=True),
                ),
                price_direction=price_direction(previous, current),
            ),
            source_title=self._feed.name or PHONES_MK_LABEL,
        )
