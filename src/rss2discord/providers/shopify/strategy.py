"""Generic Shopify storefront discovery strategy."""

from collections.abc import Callable
from decimal import Decimal
from typing import final, override

from rss2discord.models import EntryData, EntryId, SourceMetric
from rss2discord.price_amount import discount_percentage
from rss2discord.providers.shopify.bounds import SHOPIFY_LABEL
from rss2discord.providers.shopify.catalog import ShopifyCatalogClient
from rss2discord.providers.shopify.models import ShopifyProduct, ShopifyVariant
from rss2discord.providers.woocommerce.strategy import format_woocommerce_price
from rss2discord.transports.base import ScraperStrategy


@final
class ShopifyStrategy(ScraperStrategy):
    """Discover newly published products of any public Shopify storefront."""

    seed_existing_on_first_fetch = True
    require_entries_for_initialization = True

    def __init__(
        self,
        is_shutdown_requested: Callable[[], bool] = lambda: False,
    ) -> None:
        self._is_shutdown_requested = is_shutdown_requested

    @override
    def fetch_entries(self, url: str) -> tuple[list[ShopifyProduct], str]:
        products = ShopifyCatalogClient().fetch_latest_products(
            url,
            self._is_shutdown_requested,
        )
        # A product without a positive price is a placeholder, not a listing.
        return [product for product in products if product.priced_variants], (
            SHOPIFY_LABEL
        )

    @override
    def get_entry_id(self, entry: ShopifyProduct) -> EntryId:
        return EntryId(entry.product_id)

    @override
    def get_entry_data(self, entry: ShopifyProduct) -> EntryData:
        cheapest = min(entry.priced_variants, key=lambda variant: variant.price)
        return EntryData(
            title=entry.title,
            link=entry.url,
            description="",
            author="",
            timestamp=(entry.published_at.isoformat() if entry.published_at else None),
            image_url=entry.image_url,
            categories=(entry.product_type,) if entry.product_type else (),
            source_metrics=shopify_metrics(
                entry,
                cheapest,
                price_label="From" if _has_price_range(entry) else "Price",
                available=any(variant.available for variant in entry.variants),
            ),
            discount_percentage=_discount(cheapest),
        )


def shopify_metrics(
    product: ShopifyProduct,
    variant: ShopifyVariant,
    *,
    price_label: str = "Price",
    previous_price: str | None = None,
    available: bool,
) -> tuple[SourceMetric, ...]:
    metrics = [
        SourceMetric(price_label, format_shopify_price(variant.price, product)),
    ]
    if previous_price is not None:
        metrics.append(SourceMetric("Previous", previous_price, prior=True))
    if variant.compare_at_price is not None:
        metrics.append(
            SourceMetric(
                "Original",
                format_shopify_price(variant.compare_at_price, product),
            ),
        )
    metrics.append(SourceMetric("Stock", "In stock" if available else "Out of stock"))
    if product.vendor:
        metrics.append(SourceMetric("Brand", product.vendor))
    if variant.sku and len(product.variants) == 1:
        metrics.append(SourceMetric("SKU", variant.sku))
    return tuple(metrics)


def format_shopify_price(amount: Decimal, product: ShopifyProduct) -> str:
    return format_woocommerce_price(amount, product.currency)


def _has_price_range(product: ShopifyProduct) -> bool:
    return len({variant.price for variant in product.priced_variants}) > 1


def _discount(variant: ShopifyVariant) -> str | None:
    if variant.compare_at_price is None:
        return None
    return discount_percentage(variant.compare_at_price, variant.price)
