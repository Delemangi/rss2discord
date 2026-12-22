import logging
import time
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from rss2discord.app import RSSToDiscord
from rss2discord.configuration import AppConfig, FeedConfig
from rss2discord.delivery_store import DeliveryStore
from rss2discord.fetch_errors import FeedFetchError
from rss2discord.models import HealthUpdate
from rss2discord.providers.anhoch.prices import AnhochCatalog
from rss2discord.runtime.application import _process_feed_safely, _record_job_timing
from rss2discord.runtime.prices import PriceJobDependencies, build_price_jobs
from rss2discord.runtime.scheduler import JobOutcome, JobTiming
from rss2discord.transports.price_monitor import PriceMonitorDependencies
from tests.app_helpers import (
    FakeEntry,
    FakeSender,
    FakeStrategy,
    make_app,
    make_entry,
    make_feed,
)
from tests.delivery_helpers import count_delivered
from tests.runtime_helpers import FakeClock, RecordingMonitor

AnhochPriceMonitorDependencies = PriceMonitorDependencies[AnhochCatalog]


class CompleteCatalogStrategy(FakeStrategy):
    allow_missing_timestamp_after_complete_baseline = True
    seed_existing_on_first_fetch = True


class CountingStrategy(FakeStrategy):
    def __init__(self, error: FeedFetchError | None = None) -> None:
        super().__init__([])
        self.calls = 0
        self.error = error

    def fetch_entries(self, url: str) -> tuple[list[Any], str]:
        self.calls += 1
        if self.error is not None:
            raise self.error
        return super().fetch_entries(url)


def _undated(entry_id: str) -> FakeEntry:
    entry = make_entry(entry_id)
    return replace(entry, data=replace(entry.data, timestamp=None))


def _catalog_app(
    store: DeliveryStore,
    entries: list[FakeEntry],
    sender: FakeSender,
) -> tuple[RSSToDiscord, FeedConfig, CompleteCatalogStrategy]:
    feed = FeedConfig(
        id="cccenter",
        strategy="cccenter",
        url="https://cccenter.mk/shop/?orderby=date",
        webhook="https://discord.example.test/hook",
    )
    strategy = CompleteCatalogStrategy(entries)
    app = RSSToDiscord(
        AppConfig(feeds=(feed,), delay_between_posts=0, max_post_age_days=1),
        store,
        sender,
    )
    app._strategies["cccenter"] = strategy
    return app, feed, strategy


def test_fresh_catalog_baseline_is_not_delivery_and_allows_only_new_undated_ids(
    tmp_path: Path,
) -> None:
    sender = FakeSender([True])
    with DeliveryStore(tmp_path / "state.db") as store:
        app, feed, strategy = _catalog_app(
            store,
            [_undated(str(n)) for n in range(5)],
            sender,
        )
        app.process_feed(feed)
        assert store.is_feed_initialized(feed.id)
        health = store.list_health(feed.id)[0]
        assert (health.state, health.total_attempts, health.total_successes) == (
            "healthy",
            1,
            1,
        )
        assert store.has_delivered(feed.id, "0")
        assert count_delivered(store, feed.id) == 5
        assert sender.messages == []
        strategy.entries.append(_undated("new"))
        app.process_feed(feed)
        app.process_feed(feed)
        assert count_delivered(store, feed.id) == 6
        assert store.has_delivered(feed.id, "new")
        assert store.has_delivered(feed.id, "0")
        assert len(sender.messages) == 1


def test_initialized_catalog_does_not_require_manual_baseline_approval(
    tmp_path: Path,
) -> None:
    sender = FakeSender([True, True])
    with DeliveryStore(tmp_path / "state.db") as store:
        app, feed, strategy = _catalog_app(
            store,
            [_undated("legacy"), _undated("missed")],
            sender,
        )
        store.seed_feed(feed.id, ["legacy"])
        app.process_feed(feed)
        assert store.is_feed_initialized(feed.id)
        assert store.list_health(feed.id)[0].state == "healthy"
        assert [message.entry.title for message in sender.messages] == ["missed"]
        assert store.has_delivered(feed.id, "missed")
        strategy.entries.append(_undated("new"))
        app.process_feed(feed)
        assert [message.entry.title for message in sender.messages] == [
            "missed",
            "new",
        ]


def test_baseline_does_not_disable_age_filter_for_dated_catalog_entries(
    tmp_path: Path,
) -> None:
    sender = FakeSender([])
    with DeliveryStore(tmp_path / "state.db") as store:
        app, feed, strategy = _catalog_app(store, [_undated("old")], sender)
        app.process_feed(feed)
        old_entry = make_entry("dated")
        strategy.entries.append(
            replace(
                old_entry,
                data=replace(old_entry.data, timestamp="2000-01-01T00:00:00+00:00"),
            ),
        )
        app.process_feed(feed)
        assert sender.messages == []


@pytest.mark.parametrize(("feed_limit", "posts"), [(None, 0), (14, 1), (3, 0)])
def test_feed_max_post_age_overrides_the_global_limit(
    tmp_path: Path,
    feed_limit: int | None,
    posts: int,
) -> None:
    feed = make_feed("rss").model_copy(update={"max_post_age_days": feed_limit})
    entry = make_entry("late")
    published = (datetime.now(UTC) - timedelta(days=5)).isoformat()
    sender = FakeSender([True])
    with DeliveryStore(tmp_path / "state.db") as store:
        store.seed_feed(feed.id, ["old"])
        app = RSSToDiscord(
            AppConfig(feeds=(feed,), max_post_age_days=1, delay_between_posts=0),
            store,
            sender,
        )
        app._strategies["rss"] = FakeStrategy(
            [replace(entry, data=replace(entry.data, timestamp=published))],
        )
        app.process_feed(feed)
        assert len(sender.messages) == posts


def test_rss_missing_timestamp_remains_rejected_even_with_explicit_baseline(
    tmp_path: Path,
) -> None:
    feed = make_feed("rss")
    sender = FakeSender([])
    with DeliveryStore(tmp_path / "state.db") as store:
        store.seed_feed(feed.id, ["old"])
        app = RSSToDiscord(AppConfig(feeds=(feed,), max_post_age_days=1), store, sender)
        app._strategies["rss"] = FakeStrategy([_undated("new")])
        app.process_feed(feed)
        assert sender.messages == []


def test_failed_catalog_does_not_create_baseline_candidate(tmp_path: Path) -> None:
    with DeliveryStore(tmp_path / "state.db") as store:
        app, feed, _strategy = _catalog_app(store, [], FakeSender([]))
        store.seed_feed(feed.id, ["legacy"])
        app._strategies["cccenter"] = CountingStrategy(
            FeedFetchError("CCCenter", "IncompletePage"),
        )
        _process_feed_safely(feed, app.process_feed, app._store)
        assert count_delivered(store, feed.id) == 1
        assert store.list_health(feed.id)[0].state == "failed"


def test_blocked_origin_skips_peer_ordinary_and_price_jobs_across_restart(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    blocked = make_feed("blocked")
    peer = FeedConfig(
        id="peer",
        strategy="anhoch",
        url="https://example.test:443/other?secret=hidden",
        webhook="https://discord.example.test/hook",
        price_check_interval=5,
    )
    unrelated = FeedConfig(
        id="unrelated",
        url="https://other.example.test/feed",
        webhook="https://discord.example.test/hook",
    )
    feeds = (blocked, peer, unrelated)
    now = int(time.time())
    path = tmp_path / "state.db"
    with DeliveryStore(path) as store:
        app = RSSToDiscord(AppConfig(feeds=feeds), store, FakeSender([]))
        blocked_strategy = CountingStrategy(FeedFetchError("RSS", "BotChallenge"))
        app._strategies["rss"] = blocked_strategy
        _process_feed_safely(blocked, app.process_feed, app._store)
        deadline = store.get_blocked_until(blocked.id)
        assert deadline is not None
        assert deadline >= now + 21600
    with DeliveryStore(path) as store:
        app = RSSToDiscord(AppConfig(feeds=feeds), store, FakeSender([]))
        strategy = CountingStrategy()
        app._strategies["anhoch"] = strategy
        app._strategies["rss"] = strategy
        app.process_feed(peer)
        assert strategy.calls == 0
        events: list[tuple[str, float]] = []

        def factory(
            feed: FeedConfig,
            dependencies: AnhochPriceMonitorDependencies,
        ) -> RecordingMonitor:
            del dependencies
            return RecordingMonitor(feed.id, events, FakeClock(1))

        monkeypatch.setattr(
            "rss2discord.providers.registry.AnhochPriceMonitor",
            factory,
        )
        jobs = build_price_jobs(
            AppConfig(feeds=feeds),
            PriceJobDependencies(
                store,
                FakeSender([]),
                lambda _: True,
                0,
                lambda: False,
            ),
        )
        jobs[0].run()
        assert events == []
        assert store.get_blocked_until(blocked.id) == deadline
        assert store.list_health(blocked.id)[0].total_attempts == 1
        app.process_feed(unrelated)
        assert strategy.calls == 1


@pytest.mark.parametrize(
    ("error", "outcome"),
    [
        (
            FeedFetchError("RSS", "HTTPError", status_code=503, retryable=True),
            JobOutcome.UNAVAILABLE,
        ),
        (
            FeedFetchError("RSS", "HTTPError", status_code=404),
            JobOutcome.ATTEMPTED,
        ),
        (ValueError("bug"), JobOutcome.ATTEMPTED),
    ],
)
def test_only_a_temporary_fetch_failure_counts_as_an_unavailable_source(
    tmp_path: Path,
    error: Exception,
    outcome: JobOutcome,
) -> None:
    feed = make_feed("feed")

    def fail(_feed: FeedConfig) -> JobOutcome:
        raise error

    with DeliveryStore(tmp_path / "state.db") as store:
        assert _process_feed_safely(feed, fail, store) is outcome
        assert store.list_health(feed.id)[0].state == "failed"


def test_expired_block_allows_real_probe_and_healthy_recovery(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    feed = make_feed("feed")
    now = int(time.time())
    with DeliveryStore(tmp_path / "state.db") as store:
        store.record_health(
            HealthUpdate(
                feed.id,
                "ordinary",
                "blocked",
                "BotChallenge",
                now,
                False,
                False,
                0,
            ),
        )
        monkeypatch.setattr(
            "rss2discord.runtime.application.time.time",
            lambda: now + 21601,
        )
        strategy = CountingStrategy()
        app = RSSToDiscord(AppConfig(feeds=(feed,)), store, FakeSender([]))
        app._strategies["rss"] = strategy
        app.process_feed(feed)
        assert strategy.calls == 1
        assert store.get_blocked_until(feed.id) is None
        assert store.list_health(feed.id)[0].state == "empty"


def test_health_error_payload_and_logs_do_not_expose_exception_secret(
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
) -> None:
    feed = make_feed("bad")
    caplog.set_level(logging.INFO)
    with DeliveryStore(tmp_path / "state.db") as store:
        app = RSSToDiscord(AppConfig(feeds=(feed,)), store, FakeSender([]))
        app._strategies["rss"] = CountingStrategy(
            FeedFetchError("RSS", "https://secret.example/token"),
        )
        _process_feed_safely(feed, app.process_feed, app._store)
        assert store.list_health(feed.id)[0].cause == "FetchError"
        assert "secret.example" not in caplog.text


def test_successful_price_return_and_timing_do_not_erase_failure(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    feed = FeedConfig(
        id="prices",
        strategy="anhoch",
        url="https://example.test/catalog",
        webhook="https://discord.example.test/hook",
        price_check_interval=5,
    )
    with DeliveryStore(tmp_path / "state.db") as store:
        store.record_health(
            HealthUpdate(
                feed.id,
                "price",
                "failed",
                "DeliveryRetryPending",
                int(time.time()),
                True,
                True,
                200,
            ),
        )

        def factory(
            configured: FeedConfig,
            dependencies: AnhochPriceMonitorDependencies,
        ) -> RecordingMonitor:
            del dependencies
            return RecordingMonitor(configured.id, [], FakeClock(1))

        monkeypatch.setattr(
            "rss2discord.providers.registry.AnhochPriceMonitor",
            factory,
        )
        jobs = build_price_jobs(
            AppConfig(feeds=(feed,)),
            PriceJobDependencies(
                store,
                FakeSender([]),
                lambda _: True,
                0,
                lambda: False,
            ),
        )
        jobs[0].run()
        _record_job_timing(store, JobTiming(feed.id, "price", 1, 4, 6))
        record = store.list_health(feed.id)[0]
        assert record.state == "failed"
        assert record.cause == "DeliveryRetryPending"
        assert record.item_count == 200
        assert record.duration_ms == 2000
        assert record.scheduler_lag_ms == 3000


def test_price_challenge_blocks_ordinary_before_fetch(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    feed = FeedConfig(
        id="prices",
        strategy="anhoch",
        url="https://example.test/catalog",
        webhook="https://discord.example.test/hook",
        price_check_interval=5,
    )

    class BlockedMonitor:
        def scan(self) -> None:
            raise FeedFetchError("Anhoch", "AccessChallenge", status_code=403)

    def factory(
        configured: FeedConfig,
        dependencies: AnhochPriceMonitorDependencies,
    ) -> BlockedMonitor:
        del configured, dependencies
        return BlockedMonitor()

    with DeliveryStore(tmp_path / "state.db") as store:
        monkeypatch.setattr(
            "rss2discord.providers.registry.AnhochPriceMonitor",
            factory,
        )
        jobs = build_price_jobs(
            AppConfig(feeds=(feed,)),
            PriceJobDependencies(
                store,
                FakeSender([]),
                lambda _: True,
                0,
                lambda: False,
            ),
        )
        jobs[0].run()
        deadline = store.get_blocked_until(feed.id)
        assert deadline is not None
        jobs[0].run()
        app = RSSToDiscord(AppConfig(feeds=(feed,)), store, FakeSender([]))
        strategy = CountingStrategy()
        app._strategies["anhoch"] = strategy
        app.process_feed(feed)
        assert strategy.calls == 0
        assert store.list_health(feed.id)[0].total_attempts == 1
        assert store.get_blocked_until(feed.id) == deadline


def test_quiet_feed_health_tracks_nonempty_fetch_without_requiring_delivery(
    tmp_path: Path,
) -> None:
    feed = make_feed("quiet")
    sender = FakeSender([])
    with DeliveryStore(tmp_path / "state.db") as store:
        app = RSSToDiscord(AppConfig(feeds=(feed,), max_post_age_days=1), store, sender)
        strategy = FakeStrategy([])
        app._strategies["rss"] = strategy
        app.process_feed(feed)
        assert store.list_health(feed.id)[0].state == "empty"
        old_entry = make_entry("old")
        strategy.entries = [
            replace(
                old_entry,
                data=replace(old_entry.data, timestamp="2000-01-01T00:00:00+00:00"),
            ),
        ]
        app.process_feed(feed)
        record = store.list_health(feed.id)[0]
        assert record.state == "healthy"
        assert record.total_successes == 2
        assert record.total_nonempty == 1
        assert record.item_count == 1
        assert sender.messages == []


def test_expired_blocked_probe_restarts_cooldown(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    feed = make_feed("probe")
    now = int(time.time())
    with DeliveryStore(tmp_path / "state.db") as store:
        store.record_health(
            HealthUpdate(
                feed.id,
                "ordinary",
                "blocked",
                "BotChallenge",
                now,
                False,
                False,
                0,
            ),
        )
        monkeypatch.setattr(
            "rss2discord.runtime.application.time.time",
            lambda: now + 21601,
        )
        strategy = CountingStrategy(FeedFetchError("RSS", "BotChallenge"))
        app = RSSToDiscord(AppConfig(feeds=(feed,)), store, FakeSender([]))
        app._strategies["rss"] = strategy
        _process_feed_safely(feed, app.process_feed, app._store)
        assert strategy.calls == 1
        assert store.get_blocked_until(feed.id) == now + 43201
        _process_feed_safely(feed, app.process_feed, app._store)
        assert strategy.calls == 1


def test_ordinary_delivery_exception_records_only_failure_then_real_recovery(
    tmp_path: Path,
) -> None:
    feed = make_feed("delivery")
    sender = FakeSender([RuntimeError("delivery failed"), True])
    with DeliveryStore(tmp_path / "state.db") as store:
        app = make_app(store, sender, FakeStrategy([make_entry("a")]), (feed,))
        _process_feed_safely(feed, app.process_feed, app._store)
        health = store.list_health(feed.id)[0]
        assert (health.state, health.total_attempts, health.total_successes) == (
            "failed",
            1,
            0,
        )
        assert not store.has_delivered(feed.id, "a")
        _process_feed_safely(feed, app.process_feed, app._store)
        health = store.list_health(feed.id)[0]
        assert (health.state, health.total_attempts, health.total_successes) == (
            "healthy",
            2,
            1,
        )
        assert store.has_delivered(feed.id, "a")


def test_unsuccessful_send_records_delivery_failure(tmp_path: Path) -> None:
    feed = make_feed("delivery")
    with DeliveryStore(tmp_path / "state.db") as store:
        app = make_app(
            store,
            FakeSender([False]),
            FakeStrategy([make_entry("a")]),
            (feed,),
        )
        _process_feed_safely(feed, app.process_feed, app._store)
        health = store.list_health(feed.id)[0]
        assert (health.state, health.total_attempts, health.total_successes) == (
            "failed",
            1,
            0,
        )
        assert health.cause == "DeliveryRetryPending"
        assert not store.has_delivered(feed.id, "a")


@pytest.mark.parametrize("quiet_case", ["seed", "handled", "old", "empty_seed"])
def test_quiet_ordinary_processing_records_one_success(
    tmp_path: Path,
    quiet_case: str,
) -> None:
    feed = make_feed(
        "quiet",
        seed_existing_on_first_fetch=quiet_case in {"seed", "empty_seed"},
    )
    entry = make_entry("a")
    if quiet_case == "old":
        entry = replace(
            entry,
            data=replace(entry.data, timestamp="2000-01-01T00:00:00+00:00"),
        )
    entries = [] if quiet_case == "empty_seed" else [entry]
    sender = FakeSender([])
    with DeliveryStore(tmp_path / "state.db") as store:
        if quiet_case == "handled":
            store.mark_delivered(feed.id, entry.id)
        app = RSSToDiscord(
            AppConfig(feeds=(feed,), max_post_age_days=1),
            store,
            sender,
        )
        app._strategies["rss"] = FakeStrategy(entries)
        _process_feed_safely(feed, app.process_feed, app._store)
        health = store.list_health(feed.id)[0]
        assert health.state == ("empty" if quiet_case == "empty_seed" else "healthy")
        assert health.total_attempts == health.total_successes == 1
        assert health.total_nonempty == bool(entries)
        assert sender.messages == []


@pytest.mark.parametrize(
    "phase",
    ["before_fetch", "after_fetch", "post_send", "persistence"],
)
def test_interrupted_ordinary_processing_does_not_publish_health(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    phase: str,
) -> None:
    feed = make_feed("interrupted")
    with DeliveryStore(tmp_path / "state.db") as store:
        app = make_app(
            store,
            FakeSender([True]),
            FakeStrategy([make_entry("a")]),
            (feed,),
        )
        if phase == "before_fetch":
            app.request_shutdown()
        elif phase == "after_fetch":

            def fetch(_url: str) -> tuple[list[Any], str]:
                app.request_shutdown()
                return [make_entry("a")], "Source"

            monkeypatch.setattr(app._strategies["rss"], "fetch_entries", fetch)
        elif phase == "persistence":
            monkeypatch.setattr(app._discovery, "persist_delivery", lambda *_: False)
        else:

            def stop(_seconds: float) -> bool:
                app.request_shutdown()
                return False

            monkeypatch.setattr(app._runtime, "sleep", stop)
        _process_feed_safely(feed, app.process_feed, app._store)
        assert store.list_health(feed.id) == ()
