"""Delivery stage for source-neutral price monitoring."""

import logging
import time
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import replace
from decimal import Decimal
from functools import partial
from typing import Final, assert_never
from uuid import uuid4

from rss2discord.configuration import FeedConfig
from rss2discord.defaults import PRICE_HISTORY_WINDOW_DAYS
from rss2discord.discord.client import DiscordDeliveryResult
from rss2discord.discord.message import WebhookMessage
from rss2discord.models import PriceDirection, PriceHistoryContext, PriceSnapshot
from rss2discord.price_notifications import (
    PriceNotification,
    PriceNotificationDeliveryResult,
    PriceNotificationRecord,
)
from rss2discord.watchlist import send_watchlist_copy

from .contracts import (
    DeliverablePriceChange,
    PriceAlertDelivery,
    PriceChangeDeliveryDependencies,
    PriceDeliveryOutcome,
    PriceDeliveryPlan,
)
from .deals import Deal, as_deal, deal_name_key, find_deal, send_deal_copy
from .digest import build_digest_messages
from .planning import (
    finish_price_delivery,
    record_price_health,
    requires_digest,
)
from .shops import with_other_shops

logger = logging.getLogger(__name__)

# A catalog-wide sale can hold hundreds of qualifying drops; copy only the best.
MAX_DIGEST_DEALS: Final = 10
# One product is posted once per day however many colours or shops drop it,
# unless a later copy is cheaper.
SAME_NAME_DEAL_WINDOW_SECONDS: Final = 86_400


def deliver_price_changes[PriceChangeT: DeliverablePriceChange](
    changes: Iterable[PriceChangeT],
    dependencies: PriceChangeDeliveryDependencies,
    message_for: Callable[[PriceChangeT], WebhookMessage],
    *,
    plan: PriceDeliveryPlan,
    feed: FeedConfig | None = None,
    baseline_extra: Sequence[PriceSnapshot] = (),
) -> PriceDeliveryOutcome:
    materialized = tuple(changes)
    if plan.bulk:
        return _deliver_bulk(
            materialized,
            dependencies,
            message_for,
            plan=plan,
            feed=feed,
            baseline_extra=baseline_extra,
        )
    return _deliver_inline_price_changes(
        materialized,
        dependencies,
        message_for,
        plan=plan,
        feed=feed,
    )


def _deliver_inline_price_changes[PriceChangeT: DeliverablePriceChange](
    changes: Sequence[PriceChangeT],
    dependencies: PriceChangeDeliveryDependencies,
    message_for: Callable[[PriceChangeT], WebhookMessage],
    *,
    plan: PriceDeliveryPlan,
    feed: FeedConfig | None,
) -> PriceDeliveryOutcome:
    drained = _drain_before_inline(dependencies, feed)
    if drained is not None:
        return drained
    selected = set(plan.selected_ids)
    selected_changes = tuple(
        change for change in changes if change.current.product_id in selected
    )
    history_contexts: Mapping[tuple[str, str], PriceHistoryContext] | None = None
    delay_before_next = False
    had_failure = False
    for change in selected_changes:
        outcome, history_contexts, delay_before_next = _deliver_inline_change(
            change,
            dependencies,
            message_for,
            selected_changes,
            history_contexts=history_contexts,
            delay_before_next=delay_before_next,
        )
        if outcome is PriceDeliveryOutcome.INTERRUPTED:
            return outcome
        if outcome is PriceDeliveryOutcome.FAILED:
            had_failure = True
    return (
        PriceDeliveryOutcome.FAILED if had_failure else PriceDeliveryOutcome.DELIVERED
    )


def _drain_before_inline(
    dependencies: PriceChangeDeliveryDependencies,
    feed: FeedConfig | None,
) -> PriceDeliveryOutcome | None:
    if feed is None:
        return None
    drained = drain_pending_price_notifications(dependencies, feed)
    return None if drained is PriceDeliveryOutcome.DELIVERED else drained


def _deliver_inline_change[PriceChangeT: DeliverablePriceChange](
    change: PriceChangeT,
    dependencies: PriceChangeDeliveryDependencies,
    message_for: Callable[[PriceChangeT], WebhookMessage],
    candidates: Sequence[PriceChangeT],
    *,
    history_contexts: Mapping[tuple[str, str], PriceHistoryContext] | None,
    delay_before_next: bool,
) -> tuple[
    PriceDeliveryOutcome,
    Mapping[tuple[str, str], PriceHistoryContext] | None,
    bool,
]:
    """Deliver one price-change card and return the state for the next card."""
    if dependencies.delivery.is_shutdown_requested():
        return PriceDeliveryOutcome.INTERRUPTED, history_contexts, delay_before_next
    if not _wait_between_price_deliveries(dependencies.delivery, delay_before_next):
        return PriceDeliveryOutcome.INTERRUPTED, history_contexts, delay_before_next
    message, history_contexts = _price_change_message(
        change,
        dependencies,
        message_for,
        candidates,
        history_contexts,
    )
    if dependencies.delivery.is_shutdown_requested():
        return PriceDeliveryOutcome.INTERRUPTED, history_contexts, False
    result = dependencies.sender.send(message, dependencies.delivery.sleep)
    if result is DiscordDeliveryResult.DELIVERED:
        _persist_delivered_snapshot(change, dependencies)
        _copy_deal(dependencies, message, change.current)
        _copy_watched(dependencies, message)
        return PriceDeliveryOutcome.DELIVERED, history_contexts, True
    if result is DiscordDeliveryResult.INTERRUPTED:
        return PriceDeliveryOutcome.INTERRUPTED, history_contexts, False
    if dependencies.delivery.is_shutdown_requested():
        return PriceDeliveryOutcome.INTERRUPTED, history_contexts, False
    return PriceDeliveryOutcome.FAILED, history_contexts, False


def _price_change_message[PriceChangeT: DeliverablePriceChange](
    change: PriceChangeT,
    dependencies: PriceChangeDeliveryDependencies,
    message_for: Callable[[PriceChangeT], WebhookMessage],
    candidates: Sequence[PriceChangeT],
    history_contexts: Mapping[tuple[str, str], PriceHistoryContext] | None,
) -> tuple[
    WebhookMessage,
    Mapping[tuple[str, str], PriceHistoryContext] | None,
]:
    message = with_other_shops(message_for(change), change.current, dependencies)
    if message.entry.price_change_percentage is None and not message.entry.restocked:
        return message, history_contexts
    if history_contexts is None:
        history_contexts = _load_price_history_contexts(
            dependencies,
            (candidate.current for candidate in candidates),
        )
    context = history_contexts.get(
        (change.current.feed_id, change.current.product_id),
    )
    return (
        _with_deal(
            _with_price_history(message, context),
            change.current,
            context,
            dependencies.delivery,
        ),
        history_contexts,
    )


def _with_deal(
    message: WebhookMessage,
    current: PriceSnapshot,
    context: PriceHistoryContext | None,
    delivery: PriceAlertDelivery,
) -> WebhookMessage:
    """Restyle an exceptional drop as a deal; other cards pass unchanged."""
    deal = _deal_for(message, current, context, delivery)
    return message if deal is None else as_deal(message, deal)


def _deal_for(
    message: WebhookMessage,
    current: PriceSnapshot,
    context: PriceHistoryContext | None,
    delivery: PriceAlertDelivery,
) -> Deal | None:
    if delivery.deals is None:
        return None
    return find_deal(message.entry, current, context, delivery.deals)


def _record_snapshot(record: PriceNotificationRecord) -> PriceSnapshot:
    return PriceSnapshot(
        feed_id=record.feed_id,
        product_id=record.product_id,
        amount=record.current_amount,
        formatted=record.current_price,
        currency=record.currency,
        available=True if record.entry.restocked else None,
    )


def _persist_delivered_snapshot[PriceChangeT: DeliverablePriceChange](
    change: PriceChangeT,
    dependencies: PriceChangeDeliveryDependencies,
) -> None:
    dependencies.sqlite_retry_policy.execute(
        partial(
            dependencies.snapshots.upsert_price_snapshot,
            change.current,
        ),
    )


def _deliver_bulk[PriceChangeT: DeliverablePriceChange](
    changes: Sequence[PriceChangeT],
    dependencies: PriceChangeDeliveryDependencies,
    message_for: Callable[[PriceChangeT], WebhookMessage],
    *,
    plan: PriceDeliveryPlan,
    feed: FeedConfig | None,
    baseline_extra: Sequence[PriceSnapshot],
) -> PriceDeliveryOutcome:
    if feed is None:
        raise ValueError("bulk price delivery requires explicit feed context")
    messages = tuple((change, message_for(change)) for change in changes)
    notifications = tuple(
        PriceNotification(
            product_id=change.current.product_id,
            previous=change.previous,
            current=change.current,
            entry=message.entry,
            source_title=message.source_title,
        )
        for change, message in messages
    )
    observed_at = int(time.time())
    baseline_changed = tuple(notification.current for notification in notifications)
    count = dependencies.sqlite_retry_policy.execute(
        partial(
            dependencies.snapshots.record_price_scan,
            feed_id=feed.id,
            group_id=uuid4().hex,
            observed_at=observed_at,
            baseline_updates=(*baseline_changed, *baseline_extra),
            notifications=notifications,
        ),
    )
    result = deliver_price_notifications(
        dependencies,
        feed,
        feed.id,
        additional_pending=plan.additional_pending,
    )
    match result:
        case PriceNotificationDeliveryResult.DRAINED:
            finish_price_delivery(
                dependencies.snapshots,
                feed.id,
                plan.item_count or count,
            )
            return PriceDeliveryOutcome.DELIVERED
        case PriceNotificationDeliveryResult.FAILED:
            pending = dependencies.sqlite_retry_policy.execute(
                partial(
                    dependencies.snapshots.count_pending_price_notifications,
                    feed.id,
                ),
            )
            record_price_health(
                dependencies.snapshots,
                feed.id,
                "failed",
                "DeliveryRetryPending",
                pending,
            )
            return PriceDeliveryOutcome.FAILED
        case PriceNotificationDeliveryResult.INTERRUPTED:
            return PriceDeliveryOutcome.INTERRUPTED
        case unreachable:
            assert_never(unreachable)


def deliver_price_notifications(
    dependencies: PriceChangeDeliveryDependencies,
    feed: FeedConfig,
    feed_id: str,
    *,
    additional_pending: int = 0,
) -> PriceNotificationDeliveryResult:
    """Drain every pending group oldest-first, one Discord message at a time."""
    while not dependencies.delivery.is_shutdown_requested():
        group = dependencies.sqlite_retry_policy.execute(
            partial(dependencies.snapshots.load_pending_price_group, feed_id),
        )
        if group is None:
            return PriceNotificationDeliveryResult.DRAINED
        _group_id, records = group
        # Choose by the pending group itself, not by the scan that recorded it:
        # rotated confirmation can record fewer rows than the scan found, while
        # a restock burst must stay a digest even under a higher inline limit.
        restock_count = sum(1 for record in records if record.entry.restocked)
        result = (
            _deliver_digest(
                dependencies,
                feed,
                records,
                additional_pending=additional_pending,
            )
            if requires_digest(
                record_count=len(records),
                restock_count=restock_count,
                inline_limit=feed.price_inline_limit,
            )
            else _deliver_inline_cards(dependencies, feed, records)
        )
        if result is not PriceNotificationDeliveryResult.DRAINED:
            return result
    return PriceNotificationDeliveryResult.INTERRUPTED


def _deliver_inline_cards(
    dependencies: PriceChangeDeliveryDependencies,
    feed: FeedConfig,
    records: Sequence[PriceNotificationRecord],
) -> PriceNotificationDeliveryResult:
    contexts = _load_price_history_contexts(
        dependencies,
        (
            _record_snapshot(record)
            for record in records
            if record.entry.price_change_percentage is not None
            or record.entry.restocked
        ),
    )
    delay_before_next = False
    for index, record in enumerate(records):
        if dependencies.delivery.is_shutdown_requested():
            return PriceNotificationDeliveryResult.INTERRUPTED
        if not _wait_before_next(dependencies, delay_before_next):
            return PriceNotificationDeliveryResult.INTERRUPTED
        delay_before_next = False
        context = contexts.get((record.feed_id, record.product_id))
        message = _with_deal(
            _with_price_history(
                with_other_shops(
                    WebhookMessage(
                        feed=feed,
                        entry=record.entry,
                        source_title=record.source_title,
                    ),
                    _record_snapshot(record),
                    dependencies,
                ),
                context,
            ),
            _record_snapshot(record),
            context,
            dependencies.delivery,
        )
        result = dependencies.sender.send(message, dependencies.delivery.sleep)
        if result is DiscordDeliveryResult.DELIVERED:
            _mark_sent(dependencies, (record.notification_id,))
            _copy_deal(dependencies, message, _record_snapshot(record))
            _copy_watched(dependencies, message)
            delay_before_next = True
            continue
        if result is DiscordDeliveryResult.INTERRUPTED:
            return PriceNotificationDeliveryResult.INTERRUPTED
        _record_attempt(dependencies, records[index:])
        return PriceNotificationDeliveryResult.FAILED
    return PriceNotificationDeliveryResult.DRAINED


def _deliver_digest(
    dependencies: PriceChangeDeliveryDependencies,
    feed: FeedConfig,
    records: Sequence[PriceNotificationRecord],
    *,
    additional_pending: int = 0,
) -> PriceNotificationDeliveryResult:
    for index, message in enumerate(
        build_digest_messages(
            feed,
            records,
            additional_pending=additional_pending,
            history_loader=_digest_history_loader(dependencies),
        ),
    ):
        if dependencies.delivery.is_shutdown_requested():
            return PriceNotificationDeliveryResult.INTERRUPTED
        if index and not _wait_before_next(dependencies, True):
            return PriceNotificationDeliveryResult.INTERRUPTED
        result = dependencies.sender.send(message, dependencies.delivery.sleep)
        if result is DiscordDeliveryResult.DELIVERED:
            continue
        if result is DiscordDeliveryResult.INTERRUPTED:
            return PriceNotificationDeliveryResult.INTERRUPTED
        _record_attempt(dependencies, records)
        return PriceNotificationDeliveryResult.FAILED
    _mark_sent(dependencies, (record.notification_id for record in records))
    try:
        _send_digest_deals(dependencies, feed, records)
    except Exception:  # noqa: RUF100  # noqa: BROAD_EXCEPT_OK
        # The digest is delivered; a failed best-effort copy must not undo that.
        logger.exception("Deal copies for feed %s failed", feed.id)
    _copy_watched_records(dependencies, feed, records)
    return PriceNotificationDeliveryResult.DRAINED


def _send_digest_deals(
    dependencies: PriceChangeDeliveryDependencies,
    feed: FeedConfig,
    records: Sequence[PriceNotificationRecord],
) -> None:
    """Copy the best deals hidden in a digest to the deals channel.

    The digest already reached the source channel, so these copies are best
    effort and capped: a catalog-wide sale should not flood the deals channel.
    """
    if dependencies.delivery.deals is None:
        return
    drops = tuple(
        record
        for record in records
        if record.entry.price_direction is PriceDirection.DECREASE
    )
    if not drops:
        return
    contexts = _load_price_history_contexts(
        dependencies,
        (_record_snapshot(record) for record in drops),
    )
    found: list[tuple[Deal, WebhookMessage, PriceSnapshot]] = []
    for record in drops:
        context = contexts.get((record.feed_id, record.product_id))
        message = _with_price_history(
            WebhookMessage(
                feed=feed,
                entry=record.entry,
                source_title=record.source_title,
            ),
            context,
        )
        deal = _deal_for(
            message,
            _record_snapshot(record),
            context,
            dependencies.delivery,
        )
        if deal is not None:
            found.append((deal, as_deal(message, deal), _record_snapshot(record)))
    found.sort(key=lambda item: item[0].below_usual_percentage, reverse=True)
    copied = 0
    for _deal, message, current in found:
        if copied >= MAX_DIGEST_DEALS or dependencies.delivery.is_shutdown_requested():
            return
        if copied and not _wait_before_next(dependencies, True):
            return
        # Repeats of a just-posted product are skipped without using a slot.
        if _copy_deal(
            dependencies,
            with_other_shops(message, current, dependencies),
            current,
        ):
            copied += 1


def _copy_watched_records(
    dependencies: PriceChangeDeliveryDependencies,
    feed: FeedConfig,
    records: Sequence[PriceNotificationRecord],
) -> None:
    """Copy watched items out of a digest, which hides single products."""
    for record in records:
        if dependencies.delivery.is_shutdown_requested():
            return
        message = WebhookMessage(
            feed=feed,
            entry=record.entry,
            source_title=record.source_title,
        )
        if _copy_watched(dependencies, message) and not _wait_before_next(
            dependencies,
            True,
        ):
            return


def _copy_watched(
    dependencies: PriceChangeDeliveryDependencies,
    message: WebhookMessage,
) -> bool:
    return send_watchlist_copy(
        message,
        dependencies.delivery.watchlist,
        dependencies.sender,
        dependencies.delivery.sleep,
    )


def _copy_deal(
    dependencies: PriceChangeDeliveryDependencies,
    message: WebhookMessage,
    current: PriceSnapshot,
) -> bool:
    """Copy a deal card and remember its price so smaller drops skip it.

    Return whether a copy was attempted; a skipped repeat returns ``False``.
    """
    if dependencies.delivery.deals is None or message.entry.deal_reason is None:
        return False
    now = int(time.time())
    name_key = deal_name_key(message.entry.title)
    if _same_name_deal_posted(dependencies, name_key, current, now):
        logger.info(
            "Skipped deal from feed %s: the same product was just posted",
            message.feed.id,
        )
        return False
    if not send_deal_copy(message, dependencies.sender, dependencies.delivery):
        return True
    try:
        dependencies.sqlite_retry_policy.execute(
            partial(dependencies.snapshots.record_deal_post, current, now),
        )
        if name_key:
            dependencies.sqlite_retry_policy.execute(
                partial(
                    dependencies.snapshots.record_deal_title,
                    name_key,
                    current,
                    now,
                ),
            )
    except Exception:  # noqa: RUF100  # noqa: BROAD_EXCEPT_OK
        # The copy is posted; losing the record only risks one extra repost.
        logger.exception("Recording the deal from feed %s failed", message.feed.id)
    return True


def _same_name_deal_posted(
    dependencies: PriceChangeDeliveryDependencies,
    name_key: str,
    current: PriceSnapshot,
    now: int,
) -> bool:
    """Report a same-named deal posted recently at this price or lower."""
    if not name_key:
        return False
    try:
        posted = dependencies.sqlite_retry_policy.execute(
            partial(
                dependencies.snapshots.recent_deal_title,
                name_key,
                current.currency,
                since=now - SAME_NAME_DEAL_WINDOW_SECONDS,
            ),
        )
    except Exception:  # noqa: RUF100  # noqa: BROAD_EXCEPT_OK
        logger.exception("Checking recent deals for feed %s failed", current.feed_id)
        return False
    return isinstance(posted, Decimal) and posted <= current.amount


def _digest_history_loader(
    dependencies: PriceChangeDeliveryDependencies,
) -> Callable[
    [Sequence[PriceNotificationRecord]],
    Mapping[tuple[str, str], PriceHistoryContext],
]:
    """Load history only for the digest's top drops."""

    def load(
        records: Sequence[PriceNotificationRecord],
    ) -> Mapping[tuple[str, str], PriceHistoryContext]:
        return _load_price_history_contexts(
            dependencies,
            (
                PriceSnapshot(
                    feed_id=record.feed_id,
                    product_id=record.product_id,
                    amount=record.current_amount,
                    formatted=record.current_price,
                    currency=record.currency,
                )
                for record in records
            ),
        )

    return load


def _load_price_history_contexts(
    dependencies: PriceChangeDeliveryDependencies,
    observations: Iterable[PriceSnapshot],
) -> Mapping[tuple[str, str], PriceHistoryContext]:
    """Load one history context per product with a single call per feed."""
    grouped: dict[str, dict[str, PriceSnapshot]] = {}
    for observation in observations:
        grouped.setdefault(observation.feed_id, {})[observation.product_id] = (
            observation
        )
    contexts: dict[tuple[str, str], PriceHistoryContext] = {}
    for feed_id, feed_observations in grouped.items():
        loaded = dependencies.sqlite_retry_policy.execute(
            partial(
                dependencies.snapshots.load_price_history_context,
                feed_id,
                feed_observations,
            ),
        )
        contexts.update(
            ((feed_id, product_id), context) for product_id, context in loaded.items()
        )
    return contexts


def _with_price_history(
    message: WebhookMessage,
    context: PriceHistoryContext | None,
) -> WebhookMessage:
    """Attach range and restock context to an inline change or restock card."""
    if context is None:
        return message
    if (
        not context.windows
        and context.restock_outage_seconds is None
        and context.restock_count_90d is None
    ):
        return message
    if message.entry.price_change_percentage is None and not message.entry.restocked:
        return message
    entry = message.entry
    if context.windows:
        first = context.windows[0]
        entry = replace(
            entry,
            price_period_low=first.low,
            price_period_high=first.high,
            price_period_days=(
                first.days if first.days is not None else PRICE_HISTORY_WINDOW_DAYS
            ),
            price_is_period_low=first.is_low,
            price_history=context.windows,
            price_last_cheap_at=context.last_cheap_at,
        )
    if message.entry.restocked:
        entry = replace(
            entry,
            restock_outage_seconds=context.restock_outage_seconds,
            restock_count_90d=context.restock_count_90d,
        )
    return replace(message, entry=entry)


def _wait_before_next(
    dependencies: PriceChangeDeliveryDependencies,
    delay_before_next: bool,
) -> bool:
    if not delay_before_next or dependencies.delivery.delay_between_posts <= 0:
        return True
    return dependencies.delivery.sleep(dependencies.delivery.delay_between_posts)


def _mark_sent(
    dependencies: PriceChangeDeliveryDependencies,
    notification_ids: Iterable[int],
) -> None:
    dependencies.sqlite_retry_policy.execute(
        partial(
            dependencies.snapshots.mark_price_notifications_sent,
            tuple(notification_ids),
        ),
    )


def _record_attempt(
    dependencies: PriceChangeDeliveryDependencies,
    records: Iterable[PriceNotificationRecord],
) -> None:
    ids = tuple(record.notification_id for record in records)
    dependencies.sqlite_retry_policy.execute(
        partial(
            dependencies.snapshots.record_price_notification_attempt,
            ids,
            "DiscordDeliveryFailed",
        ),
    )


def drain_pending_price_notifications(
    dependencies: PriceChangeDeliveryDependencies,
    feed: FeedConfig,
) -> PriceDeliveryOutcome:
    """Drain queued outbox groups and report the delivery outcome."""
    result = deliver_price_notifications(dependencies, feed, feed.id)
    if result is PriceNotificationDeliveryResult.FAILED:
        pending = dependencies.sqlite_retry_policy.execute(
            partial(
                dependencies.snapshots.count_pending_price_notifications,
                feed.id,
            ),
        )
        dead_lettered = dependencies.sqlite_retry_policy.execute(
            partial(
                dependencies.snapshots.count_dead_lettered_price_notifications,
                feed.id,
            ),
        )
        if pending:
            cause = "DeliveryRetryPending"
            item_count = pending
        elif dead_lettered:
            cause = "DeadLetteredAlerts"
            item_count = dead_lettered
        else:
            cause = "DeliveryRetryPending"
            item_count = 0
        record_price_health(
            dependencies.snapshots,
            feed.id,
            "failed",
            cause,
            item_count,
        )
        return PriceDeliveryOutcome.FAILED
    if result is PriceNotificationDeliveryResult.DRAINED:
        return PriceDeliveryOutcome.DELIVERED
    return PriceDeliveryOutcome.INTERRUPTED


def _wait_between_price_deliveries(
    delivery: PriceAlertDelivery,
    delay_before_next: bool,
) -> bool:
    if delay_before_next and delivery.delay_between_posts > 0:
        return delivery.sleep(delivery.delay_between_posts)
    return True
