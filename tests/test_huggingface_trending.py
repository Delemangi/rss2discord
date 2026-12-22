import json
from pathlib import Path

import pytest

from rss2discord.app import RSSToDiscord
from rss2discord.configuration import AppConfig, FeedConfig
from rss2discord.delivery_store import DeliveryStore
from rss2discord.fetch_errors import FeedFetchError
from rss2discord.models import SourceMetric
from rss2discord.providers.huggingface_trending.bounds import (
    HUGGINGFACE_API_URL,
    HUGGINGFACE_TRENDING_URL,
)
from rss2discord.providers.huggingface_trending.catalog import (
    HuggingFaceTrendingClient,
    parse_trending_models,
)
from rss2discord.providers.huggingface_trending.strategy import (
    HuggingFaceTrendingStrategy,
)
from rss2discord.transports import paced_scan
from tests.app_helpers import FakeSender

type JsonObject = dict[str, object]


def model(model_id: str, *tags: str, **overrides: object) -> JsonObject:
    return {
        "_id": "6b22922f801802b2a3b60d20",
        "id": model_id,
        "likes": 4530,
        "downloads": 134345,
        "pipeline_tag": "image-text-to-text",
        "tags": ["transformers", *tags],
        "gated": False,
        **overrides,
    }


def listing(*models: object) -> bytes:
    return json.dumps(models).encode()


def test_trending_models_post_with_the_top_ranked_last(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    requested: list[str] = []

    def fetch(_scan: object, url: str) -> bytes:
        requested.append(url)
        return listing(
            model("deepseek-ai/DeepSeek-V4.1", "license:mit"),
            model(
                "nvidia/Nemotron",
                "base_model:nvidia/Base",
                "base_model:finetune:nvidia/Base",
                pipeline_tag=None,
                gated="auto",
            ),
        )

    monkeypatch.setattr(paced_scan.PacedScan, "fetch", fetch)
    strategy = HuggingFaceTrendingStrategy()

    entries, title = strategy.fetch_entries(HUGGINGFACE_TRENDING_URL)

    assert requested == [HUGGINGFACE_API_URL]
    assert title == "Hugging Face Trending"
    assert [strategy.get_entry_id(entry) for entry in entries] == [
        "nvidia/Nemotron",
        "deepseek-ai/DeepSeek-V4.1",
    ]
    data = strategy.get_entry_data(entries[1])
    assert data.link == "https://huggingface.co/deepseek-ai/DeepSeek-V4.1"
    assert data.image_url == "https://huggingface.co/api/avatars/deepseek-ai"
    assert data.source_metrics == (
        SourceMetric("Task", "Image text to text"),
        SourceMetric("Likes", "4,530"),
        SourceMetric("Downloads", "134,345"),
        SourceMetric("License", "mit"),
    )
    assert strategy.get_entry_data(entries[0]).source_metrics[2:] == (
        SourceMetric("Fine-tuned from", "nvidia/Base"),
        SourceMetric("Access", "On request"),
    )


def test_a_model_trending_after_the_first_scan_is_posted_once(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    pages = iter(
        [
            listing(model("a/one")),
            listing(model("a/two"), model("a/one")),
            listing(model("a/two")),
        ],
    )
    monkeypatch.setattr(paced_scan.PacedScan, "fetch", lambda _scan, _url: next(pages))
    feed = FeedConfig(
        id="huggingface-trending",
        strategy="huggingface_trending",
        url=HUGGINGFACE_TRENDING_URL,
        webhook="https://discord.example.test/hook",
    )
    sender = FakeSender([True])

    with DeliveryStore(tmp_path / "state.db") as store:
        app = RSSToDiscord(
            AppConfig(feeds=(feed,), delay_between_posts=0),
            store,
            sender,
        )
        app.process_feed(feed)
        assert sender.messages == []
        app.process_feed(feed)
        app.process_feed(feed)

    assert [message.entry.title for message in sender.messages] == ["a/two"]


@pytest.mark.parametrize(
    "tags",
    [
        ("base_model:quantized:a/one",),
        ("base_model:adapter:a/one",),
        ("base_model:merge:a/one",),
        ("gguf", "base_model:finetune:a/one"),
    ],
)
def test_repackaged_models_are_skipped(tags: tuple[str, ...]) -> None:
    models = parse_trending_models(listing(model("a/one", "gguf"), model("b/x", *tags)))

    assert [item.id for item in models] == ["a/one"]


def test_one_malformed_model_is_skipped() -> None:
    models = parse_trending_models(listing(model("a/one"), model("../login")))

    assert [item.id for item in models] == ["a/one"]


@pytest.mark.parametrize(
    ("content", "cause"),
    [
        (b"<html>", "InvalidResponse"),
        (b'{"error": "x"}', "InvalidResponse"),
        (listing({"id": "a/one"}), "InvalidResponse"),
        (listing(), "EmptyCatalog"),
    ],
)
def test_an_unreadable_listing_fails(content: bytes, cause: str) -> None:
    with pytest.raises(FeedFetchError, match=cause):
        parse_trending_models(content)


def test_only_the_models_page_is_accepted() -> None:
    with pytest.raises(FeedFetchError, match="InvalidUrl"):
        HuggingFaceTrendingClient().fetch_models("https://huggingface.co/spaces")
