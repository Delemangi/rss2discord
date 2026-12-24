"""Copy posts about wanted items to a personal watchlist channel."""

import logging
import re
from collections.abc import Callable
from dataclasses import replace
from decimal import Decimal
from typing import Final, cast

from rss2discord.configuration import FeedConfig, WatchlistConfig, WatchlistItem
from rss2discord.discord.client import DiscordDeliveryResult, DiscordSender
from rss2discord.discord.message import WebhookMessage
from rss2discord.listing_deals.pricing import MIN_REAL_PRICE_MKD, MKD_PER_EUR
from rss2discord.models import EntryData, PriceDirection

logger = logging.getLogger(__name__)

# Sellers here may leave the price out or type a placeholder such as "1 €".
# Elsewhere an entry without a price is an article or a discussion.
MARKETPLACE_STRATEGIES: Final = frozenset({"itmk_oglasnik", "pazar3", "reklama5"})
_AMOUNT: Final = re.compile(r"\d+(?:[.,\s]\d+)*")
_DECIMALS: Final = re.compile(r"[.,]\d{1,2}$")
_EURO: Final = re.compile(r"€|eur|еур|евр", re.IGNORECASE)


def find_watched_item(
    feed: FeedConfig,
    entry: EntryData,
    watchlist: WatchlistConfig,
) -> WatchlistItem | None:
    """Return the first watched item an entry offers, or ``None``."""
    if entry.price_direction is PriceDirection.INCREASE:
        return None
    price = _price_mkd(entry)
    if price is None and feed.strategy not in MARKETPLACE_STRATEGIES:
        return None
    title = " ".join(entry.title.casefold().split())
    for item in watchlist.items:
        if price is not None and price < item.min_price_mkd:
            continue
        if _contains(title, item.match) and not any(
            word.casefold() in title for word in item.exclude
        ):
            return item
    return None


def send_watchlist_copy(
    message: WebhookMessage,
    watchlist: WatchlistConfig | None,
    sender: DiscordSender,
    sleep: Callable[[float], bool],
) -> bool:
    """Repost a delivered card about a watched item; return whether it was tried.

    The source channel already has the post, so a failed copy is logged and
    dropped rather than retried; retrying would risk reposting the source card.
    """
    if watchlist is None:
        return False
    item = find_watched_item(message.feed, message.entry, watchlist)
    if item is None:
        return False
    copy = cast(
        WebhookMessage,
        replace(
            message,
            feed=message.feed.model_copy(update={"webhook": watchlist.webhook}),
            mention_user_id=watchlist.mention_user_id,
        ),
    )
    try:
        result = sender.send(copy, sleep)
    except Exception:  # noqa: RUF100  # noqa: BROAD_EXCEPT_OK
        # The source card is delivered; a failed copy must not fail the feed.
        logger.exception("Watchlist copy from feed %s failed", message.feed.id)
        return True
    if result is DiscordDeliveryResult.DELIVERED:
        logger.info(
            "Posted %s from feed %s to the watchlist",
            item.name,
            message.feed.id,
        )
    else:
        logger.warning(
            "Watchlist copy from feed %s failed: %s",
            message.feed.id,
            result.name,
        )
    return True


def _contains(title: str, wanted: str) -> bool:
    """Match the text itself, but not as part of a longer number."""
    text = re.escape(" ".join(wanted.casefold().split()))
    return re.search(rf"(?<!\d){text}(?!\d)", title) is not None


def _price_mkd(entry: EntryData) -> Decimal | None:
    """Read the asking price in denars; ``None`` for missing or placeholder ones."""
    value = next(
        (
            item.value
            for item in entry.source_metrics
            if item.label in {"Price", "From"}
        ),
        "",
    )
    match = _AMOUNT.search(value)
    if match is None:
        return None
    whole = _DECIMALS.sub("", match[0])
    amount = Decimal(re.sub(r"\D", "", whole))
    if _EURO.search(value):
        amount *= MKD_PER_EUR
    return amount if amount > MIN_REAL_PRICE_MKD else None
