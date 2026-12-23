import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import pytest
from pydantic import ValidationError

from rss2discord.adapters.hackernews import HackerNewsAdapter, HackerNewsItem
from rss2discord.app import RSSToDiscord
from rss2discord.configuration import AppConfig, FeedConfig
from rss2discord.delivery_store import DeliveryStore
from rss2discord.fetch_errors import FeedFetchError
from rss2discord.models import SourceMetric
from rss2discord.providers.show_hn.catalog import search_url
from rss2discord.providers.show_hn.strategy import ShowHnStrategy
from rss2discord.transports import paced_scan
from tests.app_helpers import FakeSender

type JsonObject = dict[str, object]
PAGE_URL = "https://news.ycombinator.com/show"
POSTED = datetime.now(UTC).replace(microsecond=0) - timedelta(hours=9)


def post(post_id: int, **overrides: object) -> JsonObject:
    return {
        "objectID": str(post_id),
        "title": f"Show HN: Project {post_id}",
        "url": f"https://project{post_id}.example.com/",
        "author": "maker",
        "created_at": (POSTED + timedelta(minutes=post_id)).isoformat(),
        **overrides,
    }


def serve(monkeypatch: pytest.MonkeyPatch, *pages: bytes) -> None:
    remaining = iter(pages)
    monkeypatch.setattr(
        paced_scan.PacedScan,
        "fetch",
        lambda _scan, _url: next(remaining),
    )


def results(*posts: object) -> bytes:
    return json.dumps({"hits": posts}).encode()


def test_posts_are_mapped_oldest_first(monkeypatch: pytest.MonkeyPatch) -> None:
    serve(monkeypatch, results(post(2, url=None), post(1)))
    strategy = ShowHnStrategy()

    entries, title = strategy.fetch_entries(PAGE_URL)

    assert title == "Show HN"
    assert [strategy.get_entry_id(entry) for entry in entries] == [
        "https://news.ycombinator.com/item?id=1",
        "https://news.ycombinator.com/item?id=2",
    ]
    linked, text_post = (strategy.get_entry_data(entry) for entry in entries)
    assert linked.title == "Show HN: Project 1"
    assert linked.link == "https://project1.example.com/"
    assert linked.author == "maker"
    assert linked.timestamp == (POSTED + timedelta(minutes=1)).isoformat()
    assert linked.discussion_url == "https://news.ycombinator.com/item?id=1"
    assert text_post.link == "https://news.ycombinator.com/item?id=2"


def test_a_post_is_announced_with_its_details_once_it_is_popular(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    serve(
        monkeypatch,
        results(post(1)),
        results(post(2), post(1)),
        results(post(2), post(1)),
    )
    feed = FeedConfig(
        id="show-hn",
        strategy="show_hn",
        adapter="hackernews",
        url=PAGE_URL,
        webhook="https://discord.example.test/hook",
    )
    sender = FakeSender([True])

    with DeliveryStore(tmp_path / "state.db") as store:
        app = RSSToDiscord(
            AppConfig(feeds=(feed,), delay_between_posts=0),
            store,
            sender,
        )
        app._adapters["hackernews"] = HackerNewsAdapter(
            fetch_item=lambda item_id: HackerNewsItem(
                id=item_id,
                type="story",
                text="I built this.",
                score=120,
            ),
        )
        for _ in range(3):
            app.process_feed(feed)

    (message,) = sender.messages
    assert message.entry.title == "Show HN: Project 2"
    assert message.entry.description == "I built this."
    assert SourceMetric("Points", "120") in message.entry.source_metrics


@pytest.mark.parametrize(
    ("query", "points"),
    [("", "points>=100"), ("?points=50", "points>=50")],
)
def test_the_search_asks_for_the_minimum_points(query: str, points: str) -> None:
    parameters = parse_qs(urlsplit(search_url(f"{PAGE_URL}{query}")).query)

    assert parameters == {
        "tags": ["show_hn"],
        "numericFilters": [points],
        "hitsPerPage": ["30"],
    }


@pytest.mark.parametrize(
    "url",
    [
        "http://news.ycombinator.com/show",
        "https://news.ycombinator.com/newest",
        "https://news.ycombinator.com:443/show",
        "https://example.com/show",
        "https://news.ycombinator.com/show#top",
        "https://news.ycombinator.com/show?points=0",
        "https://news.ycombinator.com/show?points=many",
        "https://news.ycombinator.com/show?p=2",
        "https://news.ycombinator.com/show?points=1&points=2",
        "https://[news/show",
    ],
)
def test_only_the_show_hn_page_is_accepted(url: str) -> None:
    with pytest.raises(FeedFetchError, match="InvalidUrl"):
        search_url(url)


@pytest.mark.parametrize("content", [b"<html>", b"{}", results({"objectID": "1"})])
def test_an_unreadable_response_fails(
    monkeypatch: pytest.MonkeyPatch,
    content: bytes,
) -> None:
    serve(monkeypatch, content)

    with pytest.raises(FeedFetchError, match="InvalidResponse"):
        ShowHnStrategy().fetch_entries(PAGE_URL)


def test_show_hn_only_accepts_the_hacker_news_adapter() -> None:
    with pytest.raises(ValidationError, match="feed adapters require"):
        FeedConfig(
            id="show-hn",
            strategy="show_hn",
            adapter="reddit",
            url=PAGE_URL,
            webhook="https://discord.example.test/hook",
        )
