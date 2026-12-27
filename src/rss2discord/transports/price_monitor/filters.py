"""Per-feed filters that decide which detected price changes are worth alerting."""

from collections.abc import Mapping, Sequence
from decimal import Decimal
from itertools import pairwise
from typing import Final

from rss2discord.configuration import FeedConfig
from rss2discord.models import PriceChangeRecord, PriceSnapshot

# A change smaller than this shows as "+0.0%" or "-0.0%" on the card, which
# tells nobody anything, so no feed alerts on it.
MIN_VISIBLE_CHANGE_PERCENTAGE: Final = Decimal("0.05")

# Some shops raise a price for a few hours and drop it back every day. A drop is
# news only when it beats every drop that alerted within this many days.
REPEATED_DROP_WINDOW_DAYS: Final = 7


def _is_suppressed(record: PriceChangeRecord, feed: FeedConfig) -> bool:
    """Report whether one detected change falls below the feed's alert bar.

    A change too small to show as a percentage is always suppressed; otherwise
    a change is suppressed when any configured filter matches. Comparisons need
    a previous amount greater than zero in the same currency; otherwise the
    change alerts because its size cannot be established.
    """
    previous = record.previous
    current = record.current
    if previous.currency != current.currency or previous.amount <= 0:
        return False
    delta = current.amount - previous.amount
    if abs(delta) / previous.amount * 100 < MIN_VISIBLE_CHANGE_PERCENTAGE:
        return True
    if feed.price_ignore_increases and delta > 0:
        return True
    if feed.price_min_change_percentage > 0:
        threshold = Decimal(str(feed.price_min_change_percentage))
        if abs(delta) / previous.amount * 100 < threshold:
            return True
    minimum = feed.price_min_change_amount
    return minimum is not None and abs(delta) < minimum


def split_price_alert_changes(
    records: Sequence[PriceChangeRecord],
    feed: FeedConfig,
) -> tuple[tuple[PriceChangeRecord, ...], tuple[PriceChangeRecord, ...]]:
    """Split detected changes into alerting and silently baselined records.

    Suppressed records keep the new snapshot so callers can advance the stored
    baseline without notifying: a filtered change must not be re-evaluated on
    every later scan. New products and formatting-only changes never reach this
    filter because they are never price changes.
    """
    alerting: list[PriceChangeRecord] = []
    suppressed: list[PriceChangeRecord] = []
    for record in records:
        target = suppressed if _is_suppressed(record, feed) else alerting
        target.append(record)
    return tuple(alerting), tuple(suppressed)


def is_price_drop(record: PriceChangeRecord) -> bool:
    return (
        record.previous.currency == record.current.currency
        and record.current.amount < record.previous.amount
    )


def split_repeated_drops(
    records: Sequence[PriceChangeRecord],
    feed: FeedConfig,
    steps_by_product: Mapping[str, Sequence[PriceSnapshot]],
) -> tuple[tuple[PriceChangeRecord, ...], tuple[PriceChangeRecord, ...]]:
    """Split alerts into news and drops back to an already announced price."""
    news: list[PriceChangeRecord] = []
    repeated: list[PriceChangeRecord] = []
    for record in records:
        steps = steps_by_product.get(record.product_id, ())
        target = repeated if _repeats_a_drop(record, feed, steps) else news
        target.append(record)
    return tuple(news), tuple(repeated)


def _repeats_a_drop(
    record: PriceChangeRecord,
    feed: FeedConfig,
    steps: Sequence[PriceSnapshot],
) -> bool:
    if not is_price_drop(record):
        return False
    earlier = (
        PriceChangeRecord(record.product_id, before, after)
        for before, after in pairwise(steps)
    )
    return any(
        is_price_drop(step)
        and step.current.currency == record.current.currency
        and step.current.amount <= record.current.amount
        and not _is_suppressed(step, feed)
        for step in earlier
    )
