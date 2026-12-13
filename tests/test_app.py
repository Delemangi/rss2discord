import logging
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest

from rss2discord.adapters import AdapterError
from rss2discord.app import RSSToDiscord
from rss2discord.configuration import AppConfig, FeedConfig
from rss2discord.delivery_store import DeliveryStore
from rss2discord.models import EntryData
from tests.app_helpers import (
    FakeAdapter,
    FakeEntry,
    FakeSender,
    FakeStrategy,
    make_app,
    make_entry,
    make_feed,
)


class FakeStrategyWithTitle(FakeStrategy):
    def __init__(self, entries: list[FakeEntry], fetched_title: str) -> None:
        super().__init__(entries)
        self._fetched_title = fetched_title

    def fetch_entries(self, url: str) -> tuple[list[Any], str]:
        return list(self.entries), self._fetched_title


class SeedOnFirstFetchStrategy(FakeStrategy):
    seed_existing_on_first_fetch = True


def test_run_waits_between_feeds(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Given
    feeds = (make_feed("first"), make_feed("second"))
    config = AppConfig(
        refresh_interval=60,
        delay_between_feeds=61,
        delay_between_posts=0,
        max_post_age_days=0,
        state_retention_days=0,
        feeds=feeds,
    )
    sender = FakeSender([])
    strategy = FakeStrategy([])
    sleep_calls: list[float] = []
    now = 0.0

    with DeliveryStore(tmp_path / "state.db") as store:
        app = RSSToDiscord(config=config, store=store, sender=sender)
        app._strategies["rss"] = strategy

        def record_sleep(seconds: float) -> bool:
            nonlocal now
            sleep_calls.append(seconds)
            now += seconds
            if len(sleep_calls) == 2:
                app.request_shutdown()
                return False
            return True

        monkeypatch.setattr(
            "rss2discord.runtime.application.time.monotonic",
            lambda: now,
        )
        monkeypatch.setattr(app._runtime, "sleep", record_sleep)

        # When
        app.run()

    # Then
    assert sleep_calls == [61, 61]


def test_same_url_delivers_independently_for_each_feed_id(tmp_path: Path) -> None:
    # Given
    primary = make_feed("primary")
    secondary = make_feed("secondary")
    sender = FakeSender([True, True])
    strategy = FakeStrategy([make_entry("entry-1")])

    # When
    with DeliveryStore(tmp_path / "state.db") as store:
        app = make_app(store, sender, strategy, (primary, secondary))
        app.process_feed(primary)
        app.process_feed(secondary)

        # Then
        assert store.has_delivered("primary", "entry-1")
        assert store.has_delivered("secondary", "entry-1")
    assert [message.feed.id for message in sender.messages] == [
        "primary",
        "secondary",
    ]


def test_first_successful_fetch_seeds_entries_before_new_delivery(
    tmp_path: Path,
) -> None:
    # Given
    feed = make_feed("anhoch")
    sender = FakeSender([True])
    strategy = SeedOnFirstFetchStrategy([make_entry("existing")])

    # When
    with DeliveryStore(tmp_path / "state.db") as store:
        app = make_app(store, sender, strategy, (feed,))
        app.process_feed(feed)
        messages_after_seed = list(sender.messages)
        strategy.entries.append(make_entry("new-product"))
        app.process_feed(feed)

        # Then
        assert store.is_feed_initialized(feed.id)
        assert store.has_delivered(feed.id, "existing")
        assert store.has_delivered(feed.id, "new-product")
    assert messages_after_seed == []
    assert [message.entry.title for message in sender.messages] == ["new-product"]


def test_configured_first_fetch_baseline_survives_restart(tmp_path: Path) -> None:
    # Given
    feed = make_feed("gitlab", seed_existing_on_first_fetch=True)
    database_path = tmp_path / "state.db"

    # When
    with DeliveryStore(database_path) as store:
        app = make_app(
            store,
            FakeSender([]),
            FakeStrategy([make_entry("existing-commit")]),
            (feed,),
        )
        app.process_feed(feed)

    sender = FakeSender([True])
    with DeliveryStore(database_path) as store:
        app = make_app(
            store,
            sender,
            FakeStrategy([make_entry("existing-commit"), make_entry("new-commit")]),
            (feed,),
        )
        app.process_feed(feed)

    with DeliveryStore(database_path) as store:
        app = make_app(
            store,
            FakeSender([]),
            FakeStrategy([make_entry("existing-commit"), make_entry("new-commit")]),
            (feed,),
        )
        app.process_feed(feed)

    # Then
    assert [message.entry.title for message in sender.messages] == ["new-commit"]


def test_configured_first_fetch_waits_for_non_empty_entries(tmp_path: Path) -> None:
    # Given
    feed = make_feed("gitlab", seed_existing_on_first_fetch=True)
    sender = FakeSender([])
    strategy = FakeStrategy([])

    # When
    with DeliveryStore(tmp_path / "state.db") as store:
        app = make_app(store, sender, strategy, (feed,))
        app.process_feed(feed)
        initialized_after_empty_fetch = store.is_feed_initialized(feed.id)
        strategy.entries.append(make_entry("first-commit"))
        app.process_feed(feed)

    # Then
    assert not initialized_after_empty_fetch
    assert sender.messages == []


def test_empty_first_fetch_initializes_before_future_delivery(tmp_path: Path) -> None:
    # Given
    feed = make_feed("anhoch")
    sender = FakeSender([True])
    strategy = SeedOnFirstFetchStrategy([])

    # When
    with DeliveryStore(tmp_path / "state.db") as store:
        app = make_app(store, sender, strategy, (feed,))
        app.process_feed(feed)
        initialized_after_empty_fetch = store.is_feed_initialized(feed.id)
        strategy.entries.append(make_entry("first-product"))
        app.process_feed(feed)

    # Then
    assert initialized_after_empty_fetch
    assert [message.entry.title for message in sender.messages] == ["first-product"]


def test_failed_delivery_is_retried_and_only_success_is_recorded(
    tmp_path: Path,
) -> None:
    # Given
    feed = make_feed("news")
    sender = FakeSender([False, True])
    strategy = FakeStrategy([make_entry("entry-1")])

    # When
    with DeliveryStore(tmp_path / "state.db") as store:
        app = make_app(store, sender, strategy, (feed,))
        app.process_feed(feed)
        first_attempt_delivered = store.has_delivered("news", "entry-1")
        app.process_feed(feed)

        # Then
        assert not first_attempt_delivered
        assert store.has_delivered("news", "entry-1")
    assert len(sender.messages) == 2


def test_duplicate_entries_in_one_fetch_are_sent_once(tmp_path: Path) -> None:
    # Given
    feed = make_feed("news")
    sender = FakeSender([True])
    strategy = FakeStrategy([make_entry("entry-1"), make_entry("entry-1")])

    # When
    with DeliveryStore(tmp_path / "state.db") as store:
        app = make_app(store, sender, strategy, (feed,))
        app.process_feed(feed)

    # Then
    assert len(sender.messages) == 1


def test_success_is_committed_before_later_delivery_crashes(tmp_path: Path) -> None:
    # Given
    feed = make_feed("news")
    sender = FakeSender([True, RuntimeError("transport crashed")])
    strategy = FakeStrategy([make_entry("entry-1"), make_entry("entry-2")])
    database_path = tmp_path / "state.db"

    # When
    with DeliveryStore(database_path) as store:
        app = make_app(store, sender, strategy, (feed,))
        with pytest.raises(RuntimeError, match="transport crashed"):
            app.process_feed(feed)

    # Then
    with DeliveryStore(database_path) as reopened_store:
        assert reopened_store.has_delivered("news", "entry-1")
        assert not reopened_store.has_delivered("news", "entry-2")


def test_configured_feed_name_wins_over_fetched_source_title(tmp_path: Path) -> None:
    # Given
    feed = FeedConfig(
        id="news",
        name="Configured Name",
        url="https://example.test/feed.xml",
        webhook="https://discord.test/news",
    )
    sender = FakeSender([True])
    strategy = FakeStrategyWithTitle(
        [make_entry("entry-1")],
        fetched_title="Fetched Title",
    )

    # When
    with DeliveryStore(tmp_path / "state.db") as store:
        app = make_app(store, sender, strategy, (feed,))
        app.process_feed(feed)

    # Then
    assert len(sender.messages) == 1
    assert sender.messages[0].source_title == "Configured Name"


def test_configured_adapter_enriches_unseen_entry_before_delivery(
    tmp_path: Path,
) -> None:
    # Given
    feed = FeedConfig(
        id="news",
        name="News",
        url="https://example.test/feed.xml",
        webhook="https://discord.test/news",
        adapter="reddit",
    )
    sender = FakeSender([True])
    raw_entry = make_entry("entry-1")
    strategy = FakeStrategy([raw_entry])
    adapter = FakeAdapter()

    # When
    with DeliveryStore(tmp_path / "state.db") as store:
        app = make_app(store, sender, strategy, (feed,))
        app._adapters["reddit"] = adapter
        app.process_feed(feed)

    # Then
    assert adapter.entries == [raw_entry]
    assert sender.messages[0].entry.author == "Adapted Author"


def test_delivered_entry_skips_adapter_enrichment(tmp_path: Path) -> None:
    # Given
    feed = FeedConfig(
        id="news",
        name="News",
        url="https://example.test/feed.xml",
        webhook="https://discord.test/news",
        adapter="reddit",
    )
    raw_entry = make_entry("entry-1")
    sender = FakeSender([])
    strategy = FakeStrategy([raw_entry])
    adapter = FakeAdapter()

    # When
    with DeliveryStore(tmp_path / "state.db") as store:
        store.mark_delivered(feed.id, raw_entry.id)
        app = make_app(store, sender, strategy, (feed,))
        app._adapters["reddit"] = adapter
        app.process_feed(feed)

    # Then
    assert adapter.entries == []
    assert sender.messages == []


def test_hackernews_adapter_requests_are_bounded_per_feed(tmp_path: Path) -> None:
    # Given
    feed = FeedConfig(
        id="news",
        name="News",
        url="https://news.ycombinator.com/rss",
        webhook="https://discord.test/news",
        adapter="hackernews",
    )
    entries = [make_entry(f"entry-{index}") for index in range(32)]
    entries[-1] = FakeEntry(
        id=entries[-1].id,
        data=replace(entries[-1].data, description="Comments"),
    )
    sender = FakeSender([True] * len(entries))
    strategy = FakeStrategy(entries)
    adapter = FakeAdapter()

    # When
    with DeliveryStore(tmp_path / "state.db") as store:
        app = make_app(store, sender, strategy, (feed,))
        app._adapters["hackernews"] = adapter
        app.process_feed(feed)

    # Then every front-page story is enriched, and one past the cap loses
    # the bare "Comments" placeholder instead of showing it as its summary
    assert len(adapter.entries) == 30
    assert len(sender.messages) == len(entries)
    assert sender.messages[-1].entry.description == ""


def _scored_entry(entry_id: str, score: int) -> FakeEntry:
    entry = make_entry(entry_id)
    return FakeEntry(id=entry.id, data=replace(entry.data, source_score=score))


def test_hackernews_min_score_skips_low_scoring_entries(
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
) -> None:
    # Given
    feed = FeedConfig(
        id="news",
        name="News",
        url="https://news.ycombinator.com/rss",
        webhook="https://discord.test/news",
        adapter="hackernews",
        hackernews_min_score=500,
        digest_threshold=None,
    )
    entries = [
        _scored_entry("low", 200),
        _scored_entry("borderline", 500),
        _scored_entry("high", 900),
    ]
    sender = FakeSender([True, True])
    strategy = FakeStrategy(entries)

    class PassthroughAdapter:
        def adapt(self, entry: Any, data: EntryData) -> EntryData:  # noqa: ANN401
            del entry
            return data

    # When
    with DeliveryStore(tmp_path / "state.db") as store:
        app = make_app(store, sender, strategy, (feed,))
        app._adapters["hackernews"] = PassthroughAdapter()
        with caplog.at_level(logging.INFO, logger="rss2discord.app"):
            app.process_feed(feed)

    # Then
    assert [message.entry.title for message in sender.messages] == [
        "borderline",
        "high",
    ]
    assert "below_score=1" in caplog.text


def test_filtered_hackernews_feed_enriches_every_candidate(tmp_path: Path) -> None:
    # Given
    feed = FeedConfig(
        id="news",
        name="News",
        url="https://news.ycombinator.com/rss",
        webhook="https://discord.test/news",
        adapter="hackernews",
        hackernews_min_score=500,
        digest_threshold=None,
    )
    entries = [make_entry(f"entry-{index}") for index in range(7)]
    sender = FakeSender([True] * len(entries))
    strategy = FakeStrategy(entries)
    adapter = FakeAdapter()

    # When
    with DeliveryStore(tmp_path / "state.db") as store:
        app = make_app(store, sender, strategy, (feed,))
        app._adapters["hackernews"] = adapter
        app.process_feed(feed)

    # Then
    assert len(adapter.entries) == len(entries)
    assert len(sender.messages) == len(entries)


def test_failed_hacker_news_enrichment_drops_the_comments_placeholder(
    tmp_path: Path,
) -> None:
    # Given
    class FailingAdapter:
        def adapt(self, entry: Any, data: EntryData) -> EntryData:  # noqa: ANN401
            del entry, data
            raise AdapterError("adapter failed")

    feed = FeedConfig(
        id="hn",
        name="HN",
        url="https://news.ycombinator.com/rss",
        webhook="https://discord.test/hn",
        adapter="hackernews",
    )
    entry = make_entry("story")
    entry = replace(entry, data=replace(entry.data, description="Comments"))
    sender = FakeSender([True])

    # When
    with DeliveryStore(tmp_path / "state.db") as store:
        app = make_app(store, sender, FakeStrategy([entry]), (feed,))
        app._adapters["hackernews"] = FailingAdapter()
        app.process_feed(feed)

    # Then
    assert [message.entry.description for message in sender.messages] == [""]


def test_adapter_failure_falls_back_per_entry(tmp_path: Path) -> None:
    # Given
    class FailingAdapter:
        def adapt(self, entry: Any, data: EntryData) -> EntryData:  # noqa: ANN401
            del entry, data
            raise AdapterError("adapter failed")

    feed = FeedConfig(
        id="news",
        name="News",
        url="https://example.test/feed.xml",
        webhook="https://discord.test/news",
        adapter="reddit",
    )
    entries = [make_entry("entry-1"), make_entry("entry-2")]
    sender = FakeSender([True, True])
    strategy = FakeStrategy(entries)

    # When
    with DeliveryStore(tmp_path / "state.db") as store:
        app = make_app(store, sender, strategy, (feed,))
        app._adapters["reddit"] = FailingAdapter()
        app.process_feed(feed)

    # Then
    assert [message.entry.title for message in sender.messages] == [
        "entry-1",
        "entry-2",
    ]
