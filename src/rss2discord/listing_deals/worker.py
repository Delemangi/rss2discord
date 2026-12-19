"""Classify delivered marketplace listings in the background and post deals."""

import logging
import queue
import time
from collections.abc import Callable
from dataclasses import dataclass, replace
from pathlib import Path
from threading import Event, Thread
from typing import Final, cast

import requests

from rss2discord.configuration import FeedConfig, ListingDealsConfig
from rss2discord.delivery_listings import (
    ListingObservation,
    ListingObservationRepository,
    TypicalPrice,
)
from rss2discord.delivery_store import DeliveryStore
from rss2discord.discord.client import DiscordDeliveryResult, DiscordWebhookClient
from rss2discord.discord.message import WebhookMessage
from rss2discord.models import EntryData, EntryId

from .classifier import (
    ListingClassifierError,
    ListingText,
    OpenAICompatibleListingClassifier,
)
from .pricing import parse_listing_price

logger = logging.getLogger(__name__)

# Listings arrive a few hundred a day; a full queue means the model is down,
# and dropping work then is better than holding memory for it.
MAX_QUEUED_LISTINGS: Final = 500
TYPICAL_PRICE_WINDOW_DAYS: Final = 90
# A seller reposting the same underpriced ad should not post it again.
REPOST_WINDOW_DAYS: Final = 30
_SECONDS_PER_DAY: Final = 86_400


@dataclass(frozen=True, slots=True)
class ListingJob:
    feed: FeedConfig
    entry_id: str
    entry: EntryData
    source_title: str


@dataclass(frozen=True, slots=True)
class ListingDeal:
    reason: str
    below_typical_percentage: int


def find_listing_deal(
    observation: ListingObservation,
    typical: TypicalPrice | None,
    rule: ListingDealsConfig,
) -> ListingDeal | None:
    """Return why a listing is underpriced, or ``None`` for an ordinary one."""
    if typical is None or typical.samples < rule.min_samples:
        return None
    saving = typical.median_mkd - observation.amount_mkd
    if saving <= 0 or saving < rule.min_savings_mkd:
        return None
    below = saving / typical.median_mkd * 100
    if (
        not rule.min_below_typical_percentage
        <= below
        <= (rule.max_below_typical_percentage)
    ):
        return None
    condition = "new" if observation.condition == "new" else "used"
    return ListingDeal(
        reason=(
            f"{int(below)}% below the typical {format_mkd(typical.median_mkd)} "
            f"for a {condition} {observation.item} "
            f"({typical.samples} recent listings)"
        ),
        below_typical_percentage=int(below),
    )


def format_mkd(amount: int) -> str:
    return f"{amount:,}".replace(",", ".") + " ден."


def listing_text(job: ListingJob) -> ListingText:
    price = next(
        (
            metric.value
            for metric in job.entry.source_metrics
            if metric.label == "Price"
        ),
        "",
    )
    return ListingText(
        category=job.feed.name or job.feed.id,
        title=job.entry.title,
        price=price,
        description=job.entry.description,
    )


class ListingDealWorker:
    """Own one thread, its own database connection, and its own sessions."""

    def __init__(
        self,
        *,
        rule: ListingDealsConfig,
        api_key: str,
        feed_ids: frozenset[str],
        database_path: Path,
        deals_webhook: str | None,
        is_shutdown_requested: Callable[[], bool],
    ) -> None:
        self._rule = rule
        self._api_key = api_key
        self._feed_ids = feed_ids
        self._database_path = database_path
        self._deals_webhook = deals_webhook if rule.post_deals else None
        self._is_shutdown_requested = is_shutdown_requested
        self._queue: queue.Queue[ListingJob] = queue.Queue(MAX_QUEUED_LISTINGS)
        self._stopped = Event()
        self._thread: Thread | None = None

    def start(self) -> None:
        self._thread = Thread(target=self._run, name="listing-deals", daemon=True)
        self._thread.start()

    def close(self) -> None:
        self._stopped.set()
        if self._thread is not None:
            self._thread.join(timeout=5)

    def submit(
        self,
        feed: FeedConfig,
        entry_id: EntryId,
        entry: EntryData,
        source_title: str,
    ) -> None:
        """Queue a delivered listing; never blocks the delivery loop."""
        if feed.id not in self._feed_ids:
            return
        try:
            self._queue.put_nowait(ListingJob(feed, str(entry_id), entry, source_title))
        except queue.Full:
            logger.warning(
                "Listing deal queue full; skipped a listing from %s",
                feed.id,
            )

    def _stopping(self) -> bool:
        return self._stopped.is_set() or self._is_shutdown_requested()

    def _run(self) -> None:
        with (
            DeliveryStore(self._database_path, initialize=False) as store,
            requests.Session() as model_session,
            requests.Session() as discord_session,
        ):
            classifier = OpenAICompatibleListingClassifier(
                session=model_session,
                base_url=self._rule.base_url,
                model=self._rule.model,
                api_key=self._api_key,
            )
            sender = DiscordWebhookClient(session=discord_session)
            while not self._stopping():
                try:
                    job = self._queue.get(timeout=0.5)
                except queue.Empty:
                    continue
                try:
                    self._process(job, classifier, store.listings, sender)
                except Exception:  # noqa: RUF100  # noqa: BROAD_EXCEPT_OK
                    logger.exception("Listing deal check failed for %s", job.feed.id)

    def _process(
        self,
        job: ListingJob,
        classifier: OpenAICompatibleListingClassifier,
        listings: ListingObservationRepository,
        sender: DiscordWebhookClient,
    ) -> None:
        text = listing_text(job)
        amount = parse_listing_price(text.price, text.description)
        if amount is None:
            _log_outcome(job, "no-price")
            return
        try:
            classification = classifier.classify(text)
        except ListingClassifierError as error:
            logger.warning(
                "Listing classification failed for %s: %s",
                job.feed.id,
                error,
            )
            return
        if not classification.offer or classification.item is None:
            _log_outcome(job, "rejected")
            return
        now = int(time.time())
        observation = ListingObservation(
            feed_id=job.feed.id,
            entry_id=job.entry_id,
            item=classification.item,
            condition="new" if classification.condition == "new" else "used",
            amount_mkd=amount,
            observed_at=now,
        )
        if not listings.record(observation):
            return
        typical = listings.typical_price(
            observation,
            since=now - TYPICAL_PRICE_WINDOW_DAYS * _SECONDS_PER_DAY,
        )
        _log_outcome(
            job,
            "recorded",
            f"item={observation.item!r} condition={observation.condition} "
            f"price={observation.amount_mkd} "
            + (
                "typical=none"
                if typical is None
                else f"typical={typical.median_mkd} samples={typical.samples}"
            ),
        )
        deal = find_listing_deal(observation, typical, self._rule)
        if deal is None:
            return
        if listings.deal_recently_posted(
            observation,
            since=now - REPOST_WINDOW_DAYS * _SECONDS_PER_DAY,
        ):
            return
        logger.info(
            "Listing deal feed=%s item=%r price=%d %s",
            job.feed.id,
            observation.item,
            observation.amount_mkd,
            deal.reason,
        )
        if self._deals_webhook is None or self._stopping():
            return
        message = WebhookMessage(
            feed=cast(
                FeedConfig,
                job.feed.model_copy(update={"webhook": self._deals_webhook}),
            ),
            entry=replace(job.entry, deal_reason=deal.reason),
            source_title=job.source_title,
        )
        result = sender.send(message, self._sleep)
        if result is DiscordDeliveryResult.DELIVERED:
            listings.mark_deal_posted(observation, now)
        elif result is DiscordDeliveryResult.FAILED:
            logger.warning("Listing deal post from %s failed", job.feed.id)

    def _sleep(self, seconds: float) -> bool:
        deadline = time.monotonic() + seconds
        while not self._stopping() and time.monotonic() < deadline:
            time.sleep(min(0.5, max(0.0, deadline - time.monotonic())))
        return not self._stopping()


def _log_outcome(job: ListingJob, outcome: str, detail: str = "") -> None:
    """Log what the classifier made of each listing, so its use can be audited."""
    logger.info(
        "Listing classified feed=%s entry=%s outcome=%s%s",
        job.feed.id,
        job.entry_id,
        outcome,
        f" {detail}" if detail else "",
    )
