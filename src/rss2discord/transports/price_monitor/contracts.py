"""Contracts stage for source-neutral price monitoring."""

from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from decimal import Decimal
from enum import StrEnum
from typing import Protocol

from rss2discord.configuration import DealsConfig, WatchlistConfig
from rss2discord.defaults import PRICE_HISTORY_WINDOW_DAYS
from rss2discord.discord.client import DiscordSender, SleepCallback
from rss2discord.models import (
    HEALTH_REMINDER_SECONDS,
    HealthNotice,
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
from rss2discord.retries import FetchRetryPolicy, SQLiteRetryPolicy


class PriceSnapshotStore(Protocol):
    """Persist source-neutral price snapshots for one feed."""

    def load_price_snapshots(
        self,
        feed_id: str,
        *,
        limit: int | None = None,
    ) -> tuple[PriceSnapshot, ...]: ...

    def upsert_price_snapshot(self, snapshot: PriceSnapshot) -> None: ...

    def upsert_price_snapshots(self, snapshots: Iterable[PriceSnapshot]) -> None: ...

    def touch_price_snapshots(
        self,
        feed_id: str,
        product_ids: Iterable[str],
    ) -> None: ...


class PriceRecoveryStore(PriceSnapshotStore, Protocol):
    def record_price_scan(
        self,
        *,
        feed_id: str,
        group_id: str,
        observed_at: int,
        baseline_updates: Iterable[PriceSnapshot],
        notifications: Iterable[PriceNotification],
    ) -> int: ...

    def load_pending_price_group(
        self,
        feed_id: str,
    ) -> tuple[str, tuple[PriceNotificationRecord, ...]] | None: ...

    def mark_price_notifications_sent(
        self,
        notification_ids: Iterable[int],
    ) -> None: ...

    def record_price_notification_attempt(
        self,
        notification_ids: Iterable[int],
        error: str | None,
    ) -> None: ...

    def count_pending_price_notifications(self, feed_id: str) -> int: ...

    def count_dead_lettered_price_notifications(self, feed_id: str) -> int: ...

    def load_price_history_context(
        self,
        feed_id: str,
        observations: Mapping[str, PriceSnapshot],
        *,
        window_days: int = PRICE_HISTORY_WINDOW_DAYS,
        now: int | None = None,
    ) -> Mapping[str, PriceHistoryContext]: ...

    def load_price_steps(
        self,
        feed_id: str,
        product_ids: Iterable[str],
        *,
        since: int,
    ) -> Mapping[str, tuple[PriceSnapshot, ...]]: ...

    def record_deal_post(self, snapshot: PriceSnapshot, posted_at: int) -> None: ...

    def record_deal_title(
        self,
        title_key: str,
        snapshot: PriceSnapshot,
        posted_at: int,
    ) -> None: ...

    def recent_deal_title(
        self,
        title_key: str,
        currency: str,
        *,
        since: int,
    ) -> Decimal | None: ...

    def known_shop_products(self, feed_id: str) -> frozenset[str]: ...

    def record_shop_products(
        self,
        feed_id: str,
        products: Iterable[ShopProduct],
    ) -> None: ...

    def find_shop_offers(
        self,
        product: ShopProduct,
        snapshot: PriceSnapshot,
        *,
        now: int | None = None,
    ) -> tuple[ShopOffer, ...]: ...

    def select_price_confirmation_subset(
        self,
        *,
        feed_id: str,
        product_ids: Iterable[str],
        limit: int,
    ) -> tuple[str, ...]: ...

    def record_health(
        self,
        update: HealthUpdate,
        *,
        reminder_seconds: int = HEALTH_REMINDER_SECONDS,
    ) -> HealthNotice: ...

    def list_price_notifications(
        self,
        feed_id: str | None = None,
        status: str | None = None,
        limit: int = 100,
    ) -> tuple[dict[str, object], ...]: ...


@dataclass(frozen=True, slots=True)
class PriceDeliveryPlan:
    selected_ids: tuple[str, ...] = ()
    bulk: bool = False
    additional_pending: int = 0
    item_count: int = 0


class PriceDeliveryOutcome(StrEnum):
    """Observable outcome of delivering one planned price change set."""

    DELIVERED = "delivered"
    FAILED = "failed"
    INTERRUPTED = "interrupted"


@dataclass(frozen=True, slots=True)
class PriceAlertDelivery:
    """Control sequential Discord delivery and observe runtime shutdown state."""

    sleep: SleepCallback
    delay_between_posts: float
    is_shutdown_requested: Callable[[], bool]
    # Where exceptional drops are copied; ``None`` disables deal detection.
    deals: DealsConfig | None = None
    # Where offers of wanted items are copied; ``None`` disables the watchlist.
    watchlist: WatchlistConfig | None = None


@dataclass(frozen=True, slots=True)
class PriceMonitorDependencies[CatalogT]:
    """Collaborators shared by one provider price-monitor scan."""

    catalog: CatalogT
    snapshots: PriceRecoveryStore
    sender: DiscordSender
    fetch_retry_policy: FetchRetryPolicy
    sqlite_retry_policy: SQLiteRetryPolicy
    delivery: PriceAlertDelivery


class DeliverablePriceChange(Protocol):
    @property
    def previous(self) -> PriceSnapshot: ...

    @property
    def current(self) -> PriceSnapshot: ...


class PriceChangeDeliveryDependencies(Protocol):
    @property
    def snapshots(self) -> PriceRecoveryStore: ...

    @property
    def sender(self) -> DiscordSender: ...

    @property
    def sqlite_retry_policy(self) -> SQLiteRetryPolicy: ...

    @property
    def delivery(self) -> PriceAlertDelivery: ...
