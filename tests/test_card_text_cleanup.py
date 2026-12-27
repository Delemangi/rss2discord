"""Small leftovers a card should not show."""

import pytest

from rss2discord.adapters.hackernews import HackerNewsAdapter, HackerNewsItem
from rss2discord.configuration import FeedConfig
from rss2discord.discord.components import build_components_v2_payload
from rss2discord.models import EntryData, SourceMetric
from rss2discord.transports.rss_text import tidy_description


def _card(
    title: str = "Title",
    description: str = "",
    *metrics: SourceMetric,
    change: str | None = None,
) -> str:
    feed = FeedConfig(
        id="feed",
        url="https://example.test/feed",
        webhook="https://discord.test/api/webhooks/id/token",
    )
    entry = EntryData(
        title=title,
        link="https://example.test/item",
        description=description,
        author="",
        timestamp=None,
        source_metrics=metrics,
        price_change_percentage=change,
    )
    return str(build_components_v2_payload(feed, entry, "Source"))


@pytest.mark.parametrize(
    ("label", "value", "expected"),
    [
        ("Apply by", "2027-01-09", "Apply by: **<t:1799539199:R>**"),
        ("Released", "2027-01-09", "Released: **<t:1799452800:R>**"),
        ("Due", "soon", "Due: **soon**"),
        ("Version", "2027-01-09", "Version: **2027-01-09**"),
    ],
)
def test_dates_show_how_far_away_they_are(
    label: str,
    value: str,
    expected: str,
) -> None:
    assert expected in _card("Title", "", SourceMetric(label, value))


def test_broken_emoji_are_removed() -> None:
    card = _card("\ufffd\ufffd\ufe0f\ufffd Gaming PC \ufffd\ufffd", "Fast \ufffd")

    assert "[Gaming PC](" in card
    assert "\ufffd" not in card
    assert "\ufe0f" not in card


def test_description_that_only_repeats_a_short_title_is_removed() -> None:
    assert "SAMSUNG a20" not in _card("Samsung A20", "SAMSUNG a20.")
    assert "Samsung A20 black" in _card("Samsung A20", "Samsung A20 black")


def test_a_change_that_rounds_to_nothing_is_hidden() -> None:
    price = SourceMetric("Price", "420 ден.")

    assert "Change" not in _card("Paste", "", price, change="-0.0%")
    assert "Change: -0.1%" in _card("Paste", "", price, change="-0.1%")


def test_session_trailers_are_removed_from_commit_messages() -> None:
    message = "Fix the page.\n\nClaude-Session: https://example.test/session"

    assert tidy_description("Fix", message) == "Fix the page."


@pytest.mark.parametrize(
    ("text", "expected"),
    [("[delayed]", ""), ("Nice", "Top comment: Nice — ann")],
)
def test_hidden_top_comment_is_left_out(text: str, expected: str) -> None:
    items = {
        1: HackerNewsItem(id=1, type="story", kids=(2,)),
        2: HackerNewsItem(id=2, type="comment", by="ann", text=text),
    }
    adapter = HackerNewsAdapter(items.get, lambda: ())
    data = EntryData(
        title="Story",
        link="https://example.test/story",
        description="Comments",
        author="",
        timestamp=None,
        discussion_url="https://news.ycombinator.com/item?id=1",
    )

    assert adapter.adapt(None, data).description == expected
