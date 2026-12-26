"""Compare a price alert with the same product in other tracked shops."""

import logging
from collections.abc import Callable, Sequence
from dataclasses import replace
from functools import partial
from itertools import batched
from typing import Final, cast

from rss2discord.configuration import FeedConfig
from rss2discord.discord.message import WebhookMessage
from rss2discord.models import EntryData, PriceSnapshot, ShopProduct
from rss2discord.watchlist import MARKETPLACE_STRATEGIES

from .contracts import PriceChangeDeliveryDependencies

logger = logging.getLogger(__name__)

# Only Macedonian shops overlap; other currencies are foreign catalogs.
COMPARED_CURRENCY: Final = "MKD"
RECORD_BATCH_PRODUCTS: Final = 2_000


def record_new_shop_products(
    feed: FeedConfig,
    snapshots: Sequence[PriceSnapshot],
    dependencies: PriceChangeDeliveryDependencies,
    entry_for: Callable[[PriceSnapshot], EntryData],
) -> None:
    """Remember the names of products this shop has not shown before."""
    compared = [snapshot for snapshot in snapshots if _is_compared(feed, snapshot)]
    if not compared:
        return
    try:
        known = dependencies.sqlite_retry_policy.execute(
            partial(dependencies.snapshots.known_shop_products, feed.id),
        )
        new = (item for item in compared if item.product_id not in known)
        for batch in batched(new, RECORD_BATCH_PRODUCTS, strict=False):
            products = tuple(
                _shop_product(snapshot, entry_for(snapshot)) for snapshot in batch
            )
            dependencies.sqlite_retry_policy.execute(
                partial(
                    dependencies.snapshots.record_shop_products,
                    feed.id,
                    products,
                ),
            )
    except Exception:  # noqa: RUF100  # noqa: BROAD_EXCEPT_OK
        # Names only add context to alerts; the price scan must still finish.
        logger.exception("Recording product names for feed %s failed", feed.id)


def with_other_shops(
    message: WebhookMessage,
    current: PriceSnapshot,
    dependencies: PriceChangeDeliveryDependencies,
) -> WebhookMessage:
    """Add other shops' prices for the same product to a price alert."""
    if not _is_compared(message.feed, current):
        return message
    try:
        offers = dependencies.sqlite_retry_policy.execute(
            partial(
                dependencies.snapshots.find_shop_offers,
                _shop_product(current, message.entry),
                current,
            ),
        )
    except Exception:  # noqa: RUF100  # noqa: BROAD_EXCEPT_OK
        # An alert without the comparison is better than no alert.
        logger.exception("Comparing shops for feed %s failed", message.feed.id)
        return message
    if not offers:
        return message
    return cast(
        WebhookMessage,
        replace(message, entry=replace(message.entry, other_shops=offers)),
    )


def _is_compared(feed: FeedConfig, snapshot: PriceSnapshot) -> bool:
    return (
        snapshot.currency == COMPARED_CURRENCY
        and feed.strategy not in MARKETPLACE_STRATEGIES
    )


def _shop_product(snapshot: PriceSnapshot, entry: EntryData) -> ShopProduct:
    return ShopProduct(snapshot.product_id, entry.title, entry.link)
