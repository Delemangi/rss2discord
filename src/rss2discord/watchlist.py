"""Copy posts about wanted items to a personal watchlist channel."""

import re
from collections.abc import Callable
from decimal import Decimal
from typing import Final

from rss2discord.configuration import FeedConfig, WatchlistConfig, WatchlistItem
from rss2discord.discord.channel_copy import send_channel_copy
from rss2discord.discord.client import DiscordSender
from rss2discord.discord.message import WebhookMessage
from rss2discord.listing_deals.pricing import MIN_REAL_PRICE_MKD, MKD_PER_EUR
from rss2discord.models import EntryData, PriceDirection

# Sellers here may leave the price out or type a placeholder such as "1 €".
# Elsewhere an entry without a price is an article or a discussion.
MARKETPLACE_STRATEGIES: Final = frozenset(
    {"itmk_oglasnik", "licitacija", "pazar3", "pazar5", "reklama5", "seprodava"},
)
_AMOUNT: Final = re.compile(r"\d+(?:[.,\s]\d+)*")
_DECIMALS: Final = re.compile(r"[.,]\d{1,2}$")
_EURO: Final = re.compile(r"€|eur|еур|евр", re.IGNORECASE)


def find_watched_item(
    feed: FeedConfig,
    entry: EntryData,
    watchlist: WatchlistConfig,
) -> WatchlistItem | None:
    """Return the first watched item an entry offers, or ``None``."""
    if feed.id in watchlist.exclude_feeds:
        return None
    if entry.price_direction is PriceDirection.INCREASE:
        return None
    price = _price_mkd(entry)
    is_marketplace = feed.strategy in MARKETPLACE_STRATEGIES
    if price is None and not is_marketplace:
        return None
    is_resold = _is_resold(feed)
    drop = _drop_percentage(entry)
    for item in watchlist.items:
        if item.marketplaces_only and not is_resold:
            continue
        if price is not None and price < item.min_price_mkd:
            continue
        if drop is not None and drop < item.min_price_drop_percentage:
            continue
        if _offers(entry, item):
            return item
    return None


def send_watchlist_copy(
    message: WebhookMessage,
    watchlist: WatchlistConfig | None,
    sender: DiscordSender,
    sleep: Callable[[float], bool],
) -> bool:
    """Repost a delivered card about a watched item; return whether it was tried."""
    if watchlist is None:
        return False
    if find_watched_item(message.feed, message.entry, watchlist) is None:
        return False
    send_channel_copy(
        message,
        watchlist.webhook,
        sender,
        sleep,
        channel="the watchlist",
        mention_user_id=watchlist.mention_user_id,
    )
    return True


def _is_resold(feed: FeedConfig) -> bool:
    """Tell marketplace ads and a shop's used goods from new ones."""
    return feed.resale or feed.strategy in MARKETPLACE_STRATEGIES


def _offers(entry: EntryData, item: WatchlistItem) -> bool:
    """Check the searched text for a wanted name and for excluded words."""
    text = entry.title
    if item.match_description:
        text = f"{text} {entry.description}"
    text = " ".join(text.casefold().split())
    names = (item.match,) if isinstance(item.match, str) else item.match
    return any(_contains(text, name) for name in names) and not any(
        word.casefold() in text for word in item.exclude
    )


def _contains(title: str, wanted: str) -> bool:
    """Match the text itself, but not as part of a longer number."""
    text = re.escape(" ".join(wanted.casefold().split()))
    return re.search(rf"(?<!\d){text}(?!\d)", title) is not None


def _drop_percentage(entry: EntryData) -> float | None:
    """Return the size of a price drop; ``None`` for other posts."""
    change = entry.price_change_percentage
    if change is None or entry.restocked:
        return None
    return -float(change.removesuffix("%"))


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
