from dataclasses import dataclass
from typing import Any, assert_never, cast

from rss2discord.app import RSSToDiscord
from rss2discord.configuration import AppConfig, FeedConfig
from rss2discord.delivery_store import DeliveryStore
from rss2discord.discord.client import (
    DiscordDeliveryResult,
    SleepCallback,
    WebhookMessage,
)
from rss2discord.models import EntryData, EntryId
from rss2discord.transports import ScraperStrategy


@dataclass(frozen=True, slots=True)
class FakeEntry:
    id: EntryId
    data: EntryData


class FakeStrategy(ScraperStrategy):
    def __init__(self, entries: list[FakeEntry]) -> None:
        self.entries = entries

    def fetch_entries(self, url: str) -> tuple[list[Any], str]:
        return list(self.entries), "Source"

    def get_entry_id(self, entry: Any) -> EntryId | None:  # noqa: ANN401
        return cast(EntryId, entry.id)

    def get_entry_data(self, entry: Any) -> EntryData:  # noqa: ANN401
        return cast(EntryData, entry.data)


class FakeAdapter:
    def __init__(self) -> None:
        self.entries: list[FakeEntry] = []

    def adapt(self, entry: Any, data: EntryData) -> EntryData:  # noqa: ANN401
        self.entries.append(entry)
        return EntryData(
            title=data.title,
            link=data.link,
            description=data.description,
            author="Adapted Author",
            timestamp=data.timestamp,
            discussion_url=data.discussion_url,
            image_url=data.image_url,
            categories=data.categories,
            source_metrics=data.source_metrics,
        )


class FakeSender:
    def __init__(self, outcomes: list[bool | RuntimeError]) -> None:
        self.outcomes = outcomes
        self.messages: list[WebhookMessage] = []

    def send(
        self,
        message: WebhookMessage,
        sleep: SleepCallback,
    ) -> DiscordDeliveryResult:
        self.messages.append(message)
        outcome = self.outcomes.pop(0)
        match outcome:
            case RuntimeError():
                raise outcome
            case bool():
                return (
                    DiscordDeliveryResult.DELIVERED
                    if outcome
                    else DiscordDeliveryResult.FAILED
                )
            case _ as unreachable:
                assert_never(unreachable)


def make_feed(
    feed_id: str,
    *,
    seed_existing_on_first_fetch: bool = False,
    digest_threshold: int | None = 100,
    stale_after_days: int | None = None,
) -> FeedConfig:
    return FeedConfig(
        id=feed_id,
        name=feed_id,
        url="https://example.test/feed.xml",
        webhook=f"https://discord.test/{feed_id}",
        seed_existing_on_first_fetch=seed_existing_on_first_fetch,
        digest_threshold=digest_threshold,
        stale_after_days=stale_after_days,
    )


def make_entry(entry_id: str) -> FakeEntry:
    return FakeEntry(
        id=EntryId(entry_id),
        data=EntryData(
            title=entry_id,
            link=f"https://example.test/{entry_id}",
            description="Description",
            author="Author",
            timestamp="2026-07-19T12:00:00+00:00",
        ),
    )


def make_app(
    store: DeliveryStore,
    sender: FakeSender,
    strategy: ScraperStrategy,
    feeds: tuple[FeedConfig, ...],
) -> RSSToDiscord:
    app = RSSToDiscord(
        config=AppConfig(
            delay_between_posts=0,
            max_post_age_days=0,
            state_retention_days=0,
            feeds=feeds,
        ),
        store=store,
        sender=sender,
    )
    app._strategies["rss"] = strategy
    return app
