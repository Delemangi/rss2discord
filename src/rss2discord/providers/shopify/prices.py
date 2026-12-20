"""Per-variant Shopify price and restock monitoring."""

from collections.abc import Callable
from dataclasses import replace
from typing import Protocol, override

from rss2discord.discord.message import WebhookMessage
from rss2discord.models import PriceSnapshot
from rss2discord.price_amount import discount_percentage
from rss2discord.providers.catalog_price_monitor import CatalogPriceMonitor
from rss2discord.providers.shopify.bounds import MAX_SHOPIFY_VARIANTS, SHOPIFY_LABEL
from rss2discord.providers.shopify.models import ShopifyOffer, ShopifyProduct
from rss2discord.providers.shopify.strategy import (
    ShopifyStrategy,
    format_shopify_price,
    shopify_metrics,
)
from rss2discord.retries import FetchRetryPolicy
from rss2discord.transports.price_monitor import price_direction


class ShopifyCatalog(Protocol):
    def fetch_catalog(
        self,
        url: str,
        *,
        retry_policy: FetchRetryPolicy,
        is_shutdown_requested: Callable[[], bool],
    ) -> tuple[ShopifyProduct, ...]: ...


class ShopifyPriceMonitor(CatalogPriceMonitor[ShopifyOffer]):
    """Track every priced variant, so each size or color alerts on its own."""

    provider = "shopify"
    label = SHOPIFY_LABEL
    empty_catalog_cause = "EmptyCatalog"
    positive_prices_only = True

    @property
    def snapshot_limit(self) -> int:
        return MAX_SHOPIFY_VARIANTS

    @override
    def _fetch_catalog(self) -> tuple[ShopifyOffer, ...]:
        catalog: ShopifyCatalog = self._dependencies.catalog
        products = catalog.fetch_catalog(
            self._feed.url,
            retry_policy=self._dependencies.fetch_retry_policy,
            is_shutdown_requested=self._dependencies.delivery.is_shutdown_requested,
        )
        return tuple(
            ShopifyOffer(product, variant)
            for product in products
            for variant in product.variants
        )

    def _snapshot(self, product: ShopifyOffer) -> PriceSnapshot:
        return PriceSnapshot(
            feed_id=self._feed.id,
            product_id=product.variant.variant_id,
            amount=product.variant.price,
            formatted=format_shopify_price(product.variant.price, product.product),
            currency=product.product.currency,
            available=product.variant.available,
        )

    def _message_for(
        self,
        product: ShopifyOffer,
        previous: PriceSnapshot,
        current: PriceSnapshot,
    ) -> WebhookMessage:
        variant = product.variant
        base = ShopifyStrategy().get_entry_data(product.product)
        return WebhookMessage(
            feed=self._feed,
            entry=replace(
                base,
                title=product.title,
                link=product.url,
                source_metrics=shopify_metrics(
                    product.product,
                    variant,
                    previous_price=previous.formatted,
                    available=variant.available,
                ),
                price_direction=price_direction(previous, current),
                discount_percentage=(
                    discount_percentage(variant.compare_at_price, variant.price)
                    if variant.compare_at_price is not None
                    else None
                ),
            ),
            source_title=self._feed.name or SHOPIFY_LABEL,
        )
