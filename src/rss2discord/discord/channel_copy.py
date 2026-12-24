"""Repost delivered cards to a second channel."""

import logging
from collections.abc import Callable
from dataclasses import replace
from typing import cast

from rss2discord.discord.client import DiscordDeliveryResult, DiscordSender
from rss2discord.discord.message import WebhookMessage

logger = logging.getLogger(__name__)


def send_channel_copy(
    message: WebhookMessage,
    webhook: str,
    sender: DiscordSender,
    sleep: Callable[[float], bool],
    *,
    channel: str,
    mention_user_id: str | None = None,
) -> bool:
    """Repost a delivered card, best effort; return whether it was delivered.

    The source channel already has the post, so a failed copy is logged and
    dropped rather than retried; retrying would risk reposting the source card.
    """
    copy = cast(
        WebhookMessage,
        replace(
            message,
            feed=message.feed.model_copy(update={"webhook": webhook}),
            mention_user_id=mention_user_id,
        ),
    )
    try:
        result = sender.send(copy, sleep)
    except Exception:  # noqa: RUF100  # noqa: BROAD_EXCEPT_OK
        # The source card is delivered; a failed copy must not fail the feed.
        logger.exception("Copy from feed %s to %s failed", message.feed.id, channel)
        return False
    if result is DiscordDeliveryResult.DELIVERED:
        logger.info("Copied a post from feed %s to %s", message.feed.id, channel)
        return True
    if result is not DiscordDeliveryResult.INTERRUPTED:
        logger.warning(
            "Copy from feed %s to %s failed: %s",
            message.feed.id,
            channel,
            result.name,
        )
    return False
