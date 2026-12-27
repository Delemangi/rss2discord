"""SQLite persistence for delivery state, price snapshots, outbox, and health."""

from __future__ import annotations

import sqlite3
import time
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path
from types import TracebackType
from typing import Final, Self

from rss2discord.defaults import (
    LISTING_HISTORY_RETENTION_DAYS,
    PRICE_HISTORY_RETENTION_DAYS,
    PRICE_HISTORY_WINDOW_DAYS,
    SENT_NOTIFICATION_RETENTION_DAYS,
)
from rss2discord.delivery_discovery import DiscoveryStateRepository
from rss2discord.delivery_health import HealthRepository
from rss2discord.delivery_history import PriceHistoryRepository
from rss2discord.delivery_listings import ListingObservationRepository
from rss2discord.delivery_notifications import PriceNotificationRepository
from rss2discord.delivery_prices import PriceSnapshotRepository
from rss2discord.delivery_schema import initialize_schema
from rss2discord.delivery_shops import ShopProductRepository, prune_shop_products
from rss2discord.models import (
    HEALTH_REMINDER_SECONDS,
    HealthNotice,
    HealthRecord,
    HealthUpdate,
    PriceHistoryContext,
    PriceSnapshot,
    ShopOffer,
    ShopProduct,
)
from rss2discord.price_notifications import (
    PriceNotification,
    PriceNotificationRecord,
)

STATE_JOURNAL_SIZE_LIMIT_BYTES: Final = 64 * 1024 * 1024
# Free space worth a full VACUUM; less is reused by later inserts anyway.
STATE_VACUUM_MIN_FREE_FRACTION: Final = 0.2


def _is_transient_lock(error: sqlite3.OperationalError) -> bool:
    message = str(error).lower()
    return "locked" in message or "busy" in message


@dataclass(frozen=True, slots=True)
class RetentionResult:
    """Rows removed by one state-retention pass."""

    delivered_entries: int = 0
    price_notifications: int = 0
    price_history: int = 0
    price_snapshots: int = 0
    price_extremes: int = 0
    availability_history: int = 0
    listing_observations: int = 0

    @property
    def total(self) -> int:
        return (
            self.delivered_entries
            + self.price_notifications
            + self.price_history
            + self.price_snapshots
            + self.price_extremes
            + self.availability_history
            + self.listing_observations
        )


class DeliveryStore:
    """Own delivery state, price snapshots, the outbox, and health."""

    def __init__(
        self,
        database_path: Path,
        *,
        read_only: bool = False,
        initialize: bool = True,
    ) -> None:
        self._database_path = database_path
        if read_only:
            self._connection = sqlite3.connect(
                database_path.resolve().as_uri() + "?mode=ro",
                uri=True,
            )
        else:
            database_path.parent.mkdir(parents=True, exist_ok=True)
            self._connection = sqlite3.connect(database_path)
        self._connection.execute("PRAGMA foreign_keys = ON")
        self._connection.execute("PRAGMA busy_timeout = 5000")
        if not read_only:
            # Per-connection settings must survive worker stores that skip
            # schema initialization.
            self._connection.execute("PRAGMA synchronous = NORMAL")
            self._connection.execute("PRAGMA temp_store = MEMORY")
            self._connection.execute(
                f"PRAGMA journal_size_limit = {STATE_JOURNAL_SIZE_LIMIT_BYTES}",
            )
        try:
            if not read_only and initialize:
                self._initialize_with_retry()
        except sqlite3.Error:
            self._connection.close()
            raise
        self._discovery = DiscoveryStateRepository(self._connection)
        self._prices = PriceSnapshotRepository(self._connection)
        self._history = PriceHistoryRepository(self._connection)
        self._notifications = PriceNotificationRepository(self._connection)
        self._health = HealthRepository(self._connection)
        self._listings = ListingObservationRepository(self._connection)
        self._shops = ShopProductRepository(self._connection)

    def _initialize_with_retry(self) -> None:
        """Retry a transient lock; a real schema or I/O failure still escapes."""
        for attempt in range(3):
            try:
                self._initialize()
            except sqlite3.OperationalError as error:
                if attempt == 2 or not _is_transient_lock(error):
                    raise
                time.sleep(0.5 * (attempt + 1))
            else:
                return

    @property
    def listings(self) -> ListingObservationRepository:
        return self._listings

    @property
    def database_path(self) -> Path:
        return self._database_path

    def __enter__(self) -> Self:
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc_value: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        self.close()

    def close(self) -> None:
        self._connection.close()

    # Ordinary delivery and initialization --------------------------------

    def has_delivered(self, feed_id: str, entry_id: str) -> bool:
        return self._discovery.has_delivered(feed_id, entry_id)

    def load_delivered_entry_ids(self, feed_id: str) -> set[str]:
        """Load one feed's delivered IDs for a scan without per-entry queries."""
        return self._discovery.load_delivered_entry_ids(feed_id)

    def mark_delivered(self, feed_id: str, entry_id: str) -> None:
        self._discovery.mark_delivered(feed_id, entry_id)

    def mark_delivered_many(
        self,
        feed_id: str,
        entry_ids: Iterable[str],
    ) -> None:
        self._discovery.mark_delivered_many(feed_id, entry_ids)

    def touch_delivered_entries(
        self,
        feed_id: str,
        entry_ids: Iterable[str],
    ) -> None:
        self._discovery.touch_delivered_entries(feed_id, entry_ids)

    def load_discovery_watermark(self, feed_id: str) -> int | None:
        return self._discovery.load_discovery_watermark(feed_id)

    def store_discovery_watermark(self, feed_id: str, max_entry_id: int) -> None:
        self._discovery.store_discovery_watermark(feed_id, max_entry_id)

    def is_feed_initialized(self, feed_id: str) -> bool:
        return self._discovery.is_feed_initialized(feed_id)

    def seed_feed(
        self,
        feed_id: str,
        entry_ids: Iterable[str],
        *,
        entry_id_scheme: int = 1,
    ) -> bool:
        return self._discovery.seed_feed(
            feed_id,
            entry_ids,
            entry_id_scheme=entry_id_scheme,
        )

    # Price snapshots -----------------------------------------------------

    def load_price_snapshots(
        self,
        feed_id: str,
        *,
        limit: int | None = None,
    ) -> tuple[PriceSnapshot, ...]:
        return self._prices.load_price_snapshots(feed_id, limit=limit)

    def upsert_price_snapshot(self, snapshot: PriceSnapshot) -> None:
        self._prices.upsert_price_snapshot(snapshot)

    def upsert_price_snapshots(self, snapshots: Iterable[PriceSnapshot]) -> None:
        self._prices.upsert_price_snapshots(snapshots)

    def touch_price_snapshots(
        self,
        feed_id: str,
        product_ids: Iterable[str],
    ) -> None:
        self._prices.touch_price_snapshots(feed_id, product_ids)

    def load_price_history_context(
        self,
        feed_id: str,
        observations: Mapping[str, PriceSnapshot],
        *,
        window_days: int = PRICE_HISTORY_WINDOW_DAYS,
        now: int | None = None,
    ) -> Mapping[str, PriceHistoryContext]:
        return self._history.load_price_history_context(
            feed_id,
            observations,
            window_days=window_days,
            now=now,
        )

    def load_price_steps(
        self,
        feed_id: str,
        product_ids: Iterable[str],
        *,
        since: int,
    ) -> Mapping[str, tuple[PriceSnapshot, ...]]:
        return self._history.load_price_steps(feed_id, product_ids, since=since)

    def record_deal_post(self, snapshot: PriceSnapshot, posted_at: int) -> None:
        self._history.record_deal_post(snapshot, posted_at)

    def record_deal_title(
        self,
        title_key: str,
        snapshot: PriceSnapshot,
        posted_at: int,
    ) -> None:
        self._history.record_deal_title(title_key, snapshot, posted_at)

    def recent_deal_title(
        self,
        title_key: str,
        currency: str,
        *,
        since: int,
    ) -> Decimal | None:
        return self._history.recent_deal_title(title_key, currency, since=since)

    # The same product in other shops -------------------------------------

    def known_shop_products(self, feed_id: str) -> frozenset[str]:
        return self._shops.known_shop_products(feed_id)

    def record_shop_products(
        self,
        feed_id: str,
        products: Iterable[ShopProduct],
    ) -> None:
        self._shops.record_shop_products(feed_id, products)

    def find_shop_offers(
        self,
        product: ShopProduct,
        snapshot: PriceSnapshot,
        *,
        now: int | None = None,
    ) -> tuple[ShopOffer, ...]:
        return self._shops.find_shop_offers(product, snapshot, now=now)

    # Durable price-notification outbox ----------------------------------

    def record_price_scan(
        self,
        *,
        feed_id: str,
        group_id: str,
        observed_at: int,
        baseline_updates: Iterable[PriceSnapshot],
        notifications: Iterable[PriceNotification],
    ) -> int:
        return self._notifications.record_price_scan(
            feed_id=feed_id,
            group_id=group_id,
            observed_at=observed_at,
            baseline_updates=baseline_updates,
            notifications=notifications,
        )

    def load_pending_price_group(
        self,
        feed_id: str,
    ) -> tuple[str, tuple[PriceNotificationRecord, ...]] | None:
        return self._notifications.load_pending_price_group(feed_id)

    def mark_price_notifications_sent(
        self,
        notification_ids: Iterable[int],
    ) -> None:
        self._notifications.mark_price_notifications_sent(notification_ids)

    def record_price_notification_attempt(
        self,
        notification_ids: Iterable[int],
        error: str | None,
    ) -> None:
        self._notifications.record_price_notification_attempt(
            notification_ids,
            error,
        )

    def count_pending_price_notifications(self, feed_id: str) -> int:
        return self._notifications.count_pending_price_notifications(feed_id)

    def count_pending_price_notifications_total(self) -> int:
        return self._notifications.count_pending_price_notifications_total()

    def count_dead_lettered_price_notifications(self, feed_id: str) -> int:
        return self._notifications.count_dead_lettered_price_notifications(feed_id)

    def count_dead_lettered_price_notifications_total(self) -> int:
        return self._notifications.count_dead_lettered_price_notifications_total()

    def list_price_notifications(
        self,
        feed_id: str | None = None,
        status: str | None = None,
        limit: int = 100,
    ) -> tuple[dict[str, object], ...]:
        return self._notifications.list_price_notifications(
            feed_id,
            status,
            limit,
        )

    # Confirmation rotation ----------------------------------------------

    def select_price_confirmation_subset(
        self,
        *,
        feed_id: str,
        product_ids: Iterable[str],
        limit: int,
    ) -> tuple[str, ...]:
        return self._notifications.select_price_confirmation_subset(
            feed_id=feed_id,
            product_ids=product_ids,
            limit=limit,
        )

    # Health --------------------------------------------------------------

    def record_health(
        self,
        update: HealthUpdate,
        *,
        reminder_seconds: int = HEALTH_REMINDER_SECONDS,
    ) -> HealthNotice:
        return self._health.record_health(
            update,
            reminder_seconds=reminder_seconds,
        )

    def get_blocked_until(self, feed_id: str) -> int | None:
        return self._health.get_blocked_until(feed_id)

    def record_job_timing(
        self,
        feed_id: str,
        job_kind: str,
        duration_ms: int,
        scheduler_lag_ms: int,
    ) -> None:
        self._health.record_job_timing(
            feed_id,
            job_kind,
            duration_ms,
            scheduler_lag_ms,
        )

    def list_health(self, feed_id: str | None = None) -> tuple[HealthRecord, ...]:
        return self._health.list_health(feed_id)

    # Maintenance ---------------------------------------------------------

    def prune_unconfigured_health(self, feed_ids: Iterable[str]) -> int:
        """Drop health rows for feeds no longer present in configuration."""
        return self._health.prune_unconfigured(feed_ids)

    def prune_old_records(self, *, retention_days: int) -> RetentionResult:
        """Delete delivered entries, notifications, and old raw price history."""
        if retention_days <= 0:
            return RetentionResult()
        now = int(time.time())
        cutoff = now - retention_days * 86_400
        sent_cutoff = (
            now - min(retention_days, SENT_NOTIFICATION_RETENTION_DAYS) * 86_400
        )
        history_cutoff = (
            now
            - max(
                retention_days,
                PRICE_HISTORY_RETENTION_DAYS,
            )
            * 86_400
        )
        with self._connection:
            delivered = self._connection.execute(
                "DELETE FROM delivered_entries WHERE delivered_at < ?",
                (cutoff,),
            ).rowcount
            notifications = self._connection.execute(
                "DELETE FROM price_notifications "
                "WHERE dead_lettered_at < ? OR (status = 'sent' "
                "AND dead_lettered_at IS NULL "
                "AND COALESCE(sent_at, last_attempt_at, observed_at) < ?)",
                (cutoff, sent_cutoff),
            ).rowcount
            # Keep the newest raw row per product as a baseline, while the
            # extremes table preserves all-time lows and highs without it.
            history = self._connection.execute(
                "DELETE FROM price_history WHERE observed_at < ? AND EXISTS ("
                "SELECT 1 FROM price_history AS newer "
                "WHERE newer.feed_id = price_history.feed_id "
                "AND newer.product_id = price_history.product_id "
                "AND newer.observed_at > price_history.observed_at)",
                (history_cutoff,),
            ).rowcount
            evicted_history = self._connection.execute(
                "DELETE FROM price_history WHERE EXISTS ("
                "SELECT 1 FROM price_snapshots AS snapshot "
                "WHERE snapshot.feed_id = price_history.feed_id "
                "AND snapshot.product_id = price_history.product_id "
                "AND snapshot.last_seen_at < ?)",
                (cutoff,),
            ).rowcount
            availability = self._connection.execute(
                "DELETE FROM availability_history WHERE observed_at < ? AND EXISTS ("
                "SELECT 1 FROM availability_history AS newer "
                "WHERE newer.feed_id = availability_history.feed_id "
                "AND newer.product_id = availability_history.product_id "
                "AND newer.observed_at > availability_history.observed_at)",
                (history_cutoff,),
            ).rowcount
            evicted_availability = self._connection.execute(
                "DELETE FROM availability_history WHERE EXISTS ("
                "SELECT 1 FROM price_snapshots AS snapshot "
                "WHERE snapshot.feed_id = availability_history.feed_id "
                "AND snapshot.product_id = availability_history.product_id "
                "AND snapshot.last_seen_at < ?)",
                (cutoff,),
            ).rowcount
            extremes = self._connection.execute(
                "DELETE FROM price_extremes WHERE EXISTS ("
                "SELECT 1 FROM price_snapshots AS snapshot "
                "WHERE snapshot.feed_id = price_extremes.feed_id "
                "AND snapshot.product_id = price_extremes.product_id "
                "AND snapshot.last_seen_at < ?)",
                (cutoff,),
            ).rowcount
            snapshots = self._connection.execute(
                "DELETE FROM price_snapshots WHERE last_seen_at < ?",
                (cutoff,),
            ).rowcount
            prune_shop_products(self._connection)
        return RetentionResult(
            delivered_entries=max(0, delivered),
            price_notifications=max(0, notifications),
            price_history=max(0, history + evicted_history),
            price_snapshots=max(0, snapshots),
            price_extremes=max(0, extremes),
            availability_history=max(0, availability + evicted_availability),
            listing_observations=self._listings.prune(
                now - LISTING_HISTORY_RETENTION_DAYS * 86_400,
            ),
        )

    def vacuum(self) -> bool:
        """Reclaim free pages after pruning; call before other writers start.

        VACUUM rewrites every page, and in WAL mode every rewritten page also
        lands in the WAL, so a full pass after pruning one row wrote a WAL as
        big as the database on each restart. Run it only when at least
        ``STATE_VACUUM_MIN_FREE_FRACTION`` of the file is free, and truncate
        the WAL afterwards. Returns whether it ran.
        """
        page_count = self._pragma_int("page_count")
        free_pages = self._pragma_int("freelist_count")
        if page_count <= 0 or free_pages / page_count < STATE_VACUUM_MIN_FREE_FRACTION:
            return False
        self._connection.execute("VACUUM")
        self._connection.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        return True

    def _pragma_int(self, name: str) -> int:
        row = self._connection.execute(f"PRAGMA {name}").fetchone()
        return int(row[0]) if row is not None else 0

    # SQLite schema and migrations ---------------------------------------

    def _initialize(self) -> None:
        initialize_schema(self._connection)
