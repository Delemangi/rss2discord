"""Recognise exceptional price drops and copy them to a shared deals channel."""

import logging
import re
from dataclasses import dataclass, replace
from decimal import ROUND_DOWN, Decimal
from typing import Final, cast

from rss2discord.configuration import DealsConfig, FeedConfig
from rss2discord.discord.client import DiscordDeliveryResult, DiscordSender
from rss2discord.discord.message import WebhookMessage
from rss2discord.models import (
    EntryData,
    PriceDirection,
    PriceHistoryContext,
    PriceSnapshot,
)

from .contracts import PriceAlertDelivery

logger = logging.getLogger(__name__)

# A drop this far below the usual price is more often a shop's pricing mistake
# than a sale, so the card says so instead of presenting it as a bargain.
SUSPECTED_PRICE_ERROR_PERCENTAGE: Final = Decimal(80)
# Words that name a colour or a product type rather than the product itself,
# in English, Macedonian, and Albanian (Gjirafa50 Kosovo), so colour variants
# and the same product sold by several shops share one name.
_NAME_NOISE_WORDS: Final = frozenset(
    {
        "black",
        "white",
        "red",
        "blue",
        "green",
        "grey",
        "gray",
        "silver",
        "gold",
        "pink",
        "purple",
        "yellow",
        "orange",
        "beige",
        "navy",
        "црна",
        "црн",
        "црно",
        "бела",
        "бел",
        "бело",
        "сива",
        "сив",
        "сребрена",
        "црвена",
        "сина",
        "зелена",
        "розова",
        "e",
        "i",
        "me",
        "të",
        "zezë",
        "zeze",
        "zi",
        "bardhë",
        "bardhe",
        "kuqe",
        "kaltër",
        "gjelbër",
        "hirtë",
        "argjendtë",
        "gaming",
        "mouse",
        "keyboard",
        "headset",
        "headphones",
        "microphone",
    },
)
_NAME_WORD: Final = re.compile(r"\w+")


@dataclass(frozen=True, slots=True)
class Deal:
    reason: str
    below_usual_percentage: Decimal


def find_deal(
    entry: EntryData,
    current: PriceSnapshot,
    context: PriceHistoryContext | None,
    rule: DealsConfig,
) -> Deal | None:
    """Return why a price drop is exceptional, or ``None`` for an ordinary one.

    A deal must set a new low for the product since tracking began, sit far
    enough below its usual price, and save a meaningful amount. Prices that
    flip between two values never pass, because their usual price already
    includes the low, and returning to an earlier low is not a new low. After
    a deal is posted, the next one must undercut it by the minimum saving
    too, so a price inching down does not repost it, while a slow slide
    still reposts once its total drop counts.
    """
    if (
        context is None
        or entry.price_direction is not PriceDirection.DECREASE
        or current.available is False
        or not context.is_new_low
        or context.usual_amount is None
        or context.usual_formatted is None
        or context.tracked_days is None
        or context.tracked_days < rule.min_tracked_days
        or context.usual_amount <= 0
    ):
        return None
    min_saving = rule.min_savings.get(current.currency)
    saving = context.usual_amount - current.amount
    if min_saving is None or saving <= 0 or saving < min_saving:
        return None
    last_deal = context.last_deal_amount
    if last_deal is not None and last_deal - current.amount < min_saving:
        return None
    below = saving / context.usual_amount * 100
    if below < Decimal(str(rule.min_below_usual_percentage)):
        return None
    shown = below.quantize(Decimal(1), rounding=ROUND_DOWN)
    reason = (
        f"{shown}% below the usual {context.usual_formatted} · "
        f"lowest price in {context.tracked_days} days of tracking"
    )
    if below >= SUSPECTED_PRICE_ERROR_PERCENTAGE:
        reason = f"Possible pricing error · {reason}"
    return Deal(reason=reason, below_usual_percentage=below)


def deal_name_key(title: str) -> str:
    """Name a product the same way across colour variants and shops.

    Only names with a model number qualify: without one, a dropped colour
    word could merge different products such as "Blue Yeti" and "Yeti", so an
    empty key is returned and the deal is never skipped as a repeat.
    """
    words = {
        word
        for word in _NAME_WORD.findall(title.casefold())
        if word not in _NAME_NOISE_WORDS
    }
    if len(words) < 3 or not any(char.isdigit() for word in words for char in word):
        return ""
    return " ".join(sorted(words))


def as_deal(message: WebhookMessage, deal: Deal) -> WebhookMessage:
    """Mark a card as a great deal so it renders with the deal styling."""
    return cast(
        WebhookMessage,
        replace(message, entry=replace(message.entry, deal_reason=deal.reason)),
    )


def send_deal_copy(
    message: WebhookMessage,
    sender: DiscordSender,
    delivery: PriceAlertDelivery,
) -> bool:
    """Repost a delivered deal card to the deals channel, best effort.

    The source channel already has the alert, so a failed copy is logged and
    dropped rather than retried; retrying would risk reposting the source card.
    """
    rule = delivery.deals
    if rule is None or message.entry.deal_reason is None:
        return False
    copy = WebhookMessage(
        feed=cast(
            FeedConfig,
            message.feed.model_copy(update={"webhook": rule.webhook}),
        ),
        entry=message.entry,
        source_title=message.source_title,
    )
    try:
        result = sender.send(copy, delivery.sleep)
    except Exception:  # noqa: RUF100  # noqa: BROAD_EXCEPT_OK
        # The source card is delivered; a failed copy must not fail the feed.
        logger.exception("Deal copy from feed %s failed", message.feed.id)
        return False
    if result is DiscordDeliveryResult.DELIVERED:
        logger.info("Posted deal from feed %s to the deals channel", message.feed.id)
        return True
    if result is not DiscordDeliveryResult.INTERRUPTED:
        logger.warning(
            "Deal copy from feed %s failed: %s",
            message.feed.id,
            result.name,
        )
    return False
