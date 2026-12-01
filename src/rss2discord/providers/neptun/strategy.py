"""Neptun category product strategy."""

from decimal import Decimal
from typing import Final, final, override
from zoneinfo import ZoneInfo

from rss2discord.models import EntryData, EntryId, SourceMetric
from rss2discord.price_amount import discount_percentage, format_mkd
from rss2discord.providers.neptun.catalog import (
    NeptunCatalogClient,
)
from rss2discord.providers.neptun.http import NEPTUN_LABEL, NEPTUN_ORIGIN
from rss2discord.providers.neptun.models import NeptunProduct
from rss2discord.transports.base import ScraperStrategy

NEPTUN_TIME_ZONE: Final = "Europe/Skopje"
_LOW_STOCK_LIMIT: Final = 10


@final
class NeptunStrategy(ScraperStrategy):
    """Discover the newest products from one configured Neptun category."""

    seed_existing_on_first_fetch: bool = True
    require_entries_for_initialization: bool = True

    @override
    def fetch_entries(self, url: str) -> tuple[list[NeptunProduct], str]:
        return list(NeptunCatalogClient().fetch_latest_products(url)), NEPTUN_LABEL

    @override
    def get_entry_id(self, entry: NeptunProduct) -> EntryId:
        return EntryId(str(entry.id))

    @override
    def get_entry_data(self, entry: NeptunProduct) -> EntryData:
        metrics = [
            SourceMetric(
                "Price",
                format_neptun_mkd(entry.actual_price)
                if entry.actual_price > 0
                else "Ask for price",
            ),
        ]
        if entry.actual_price > 0 and entry.regular_price != entry.actual_price:
            metrics.append(
                SourceMetric("Original", format_neptun_mkd(entry.regular_price)),
            )
        metrics.extend(neptun_detail_metrics(entry))
        discount = (
            discount_percentage(entry.regular_price, entry.actual_price)
            if entry.actual_price > 0 and entry.regular_price != entry.actual_price
            else None
        )
        return EntryData(
            title=entry.title,
            link=(
                f"{NEPTUN_ORIGIN}/categories/{entry.category.url.strip('/')}/"
                f"{entry.url.strip('/')}"
            ),
            description="",
            author="",
            timestamp=entry.date_inserted.replace(
                tzinfo=ZoneInfo(NEPTUN_TIME_ZONE),
            ).isoformat(),
            image_url=(
                f"{NEPTUN_ORIGIN}/{entry.thumbnail.lstrip('/')}"
                if entry.thumbnail
                else None
            ),
            categories=(entry.category.name,),
            source_metrics=tuple(metrics),
            discount_percentage=discount,
        )


def neptun_detail_metrics(product: NeptunProduct) -> tuple[SourceMetric, ...]:
    """Return the availability, warranty, and identity details worth showing."""
    metrics = [
        SourceMetric("Manufacturer", product.manufacturer.name),
        SourceMetric("Code", product.code_number),
        SourceMetric(
            "Online",
            "Available"
            if product.available_online and product.available_webshop
            else "Unavailable",
        ),
    ]
    if product.warranty > 0:
        metrics.append(SourceMetric("Warranty", f"{product.warranty} months"))
    metrics.append(SourceMetric("Stock", _neptun_stock_label(product)))
    return tuple(metrics)


def _neptun_stock_label(product: NeptunProduct) -> str:
    if product.quantity > 0:
        if product.quantity <= _LOW_STOCK_LIMIT:
            return f"Only {product.quantity} left"
        return "In stock"
    if product.preorder:
        return "Available for preorder"
    return "Out of stock"


def format_neptun_mkd(amount: int | Decimal) -> str:
    return format_mkd(amount)
