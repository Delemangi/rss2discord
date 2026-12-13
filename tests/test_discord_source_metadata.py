import json
from typing import Literal

import pytest

from rss2discord.configuration import FeedStrategyName
from rss2discord.discord.client import WebhookMessage
from rss2discord.discord.components import METRICS_GAP
from rss2discord.models import EntryData, PriceDirection, SourceMetric
from tests.discord_components_helpers import (
    build_payload,
    get_all_components,
    get_metadata_content,
    get_metrics_content,
    get_text_display_contents,
    make_message,
)


@pytest.mark.parametrize(
    ("strategy", "url", "expected_footer"),
    [
        (
            "xenforo",
            "https://forum.example.com/threads/topic.12345/",
            "-# Forum • News",
        ),
        ("itmk_oglasnik", "https://forum.it.mk/oglasnik/", "-# IT.mk Oglasnik • News"),
        ("anhoch", "https://www.anhoch.com/products", "-# Anhoch • News"),
        ("setec", "https://setec.mk/e-prodazba", "-# Setec • News"),
        (
            "reklama5",
            "https://reklama5.mk/Search?cat=584&sell=1&buy=0&trade=0&includeOld=1&includeNew=1",
            "-# Reklama5 • News",
        ),
        ("rss", "https://www.reddit.com/r/python/.rss", "-# Reddit • News"),
        ("rss", "https://reddit.com/r/python/.rss", "-# Reddit • News"),
        ("rss", "https://old.reddit.com/r/python/.rss", "-# Reddit • News"),
        ("rss", "https://news.ycombinator.com/rss", "-# Hacker News • News"),
        # A generic RSS feed leads with its own title, not the transport label.
        ("rss", "https://example.test/feed.xml", "-# News"),
        ("rss", "https://blog.example.com/feed.xml", "-# News"),
    ],
    ids=[
        "xenforo-forum",
        "itmk-oglasnik",
        "anhoch",
        "setec",
        "reklama5",
        "reddit-www",
        "reddit-bare",
        "reddit-subdomain",
        "hacker-news",
        "generic-rss",
        "other-rss",
    ],
)
def test_components_v2_payload_renders_source_label(
    strategy: FeedStrategyName,
    url: str,
    expected_footer: str,
) -> None:
    # Given
    message = make_message(
        strategy=strategy,
        url=url,
        entry=EntryData(
            title="Entry",
            link="https://example.test/entry",
            description="",
            author="",
            timestamp=None,
        ),
    )

    # When
    metadata = get_metadata_content(message)

    # Then
    assert metadata == expected_footer


def test_generic_rss_footer_omits_the_transport_label() -> None:
    # Given - a generic RSS feed with its own title
    message = make_message(
        entry=EntryData(
            title="Entry",
            link="https://example.test/entry",
            description="",
            author="",
            timestamp=None,
            categories=("world",),
        ),
        source_title="Example Feed",
    )

    # When
    metadata = get_metadata_content(message)

    # Then - the feed title replaces the generic transport label
    assert metadata == "-# Example Feed • world"
    assert "RSS" not in metadata


def test_generic_rss_footer_keeps_transport_label_without_a_distinct_title() -> None:
    # Given - a generic RSS feed whose title is the transport label itself
    message = make_message(
        entry=EntryData(
            title="Entry",
            link="https://example.test/entry",
            description="",
            author="",
            timestamp=None,
        ),
        source_title="RSS",
    )

    # When
    metadata = get_metadata_content(message)

    # Then - the label is not dropped without a replacement
    assert metadata == "-# RSS"


def test_components_v2_payload_renders_hacker_news_discussion_link() -> None:
    # Given - HN article with distinct discussion URL
    message = make_message(
        url="https://news.ycombinator.com/rss",
        entry=EntryData(
            title="Show HN: My Project",
            link="https://example.com/project",
            description="",
            author="",
            timestamp=None,
            discussion_url="https://news.ycombinator.com/item?id=12345",
        ),
    )

    # When
    metadata = get_metadata_content(message)

    # Then
    assert "-# Hacker News • News" in metadata
    assert "Discussion" not in metadata
    assert get_link_buttons(message) == [
        ("Discussion", "https://news.ycombinator.com/item?id=12345", True),
    ]


@pytest.mark.parametrize(
    ("adapter", "expected_label"),
    [("hackernews", "Hacker News"), ("reddit", "Reddit")],
)
def test_components_v2_payload_renders_configured_adapter_label(
    adapter: Literal["hackernews", "reddit"],
    expected_label: str,
) -> None:
    # Given
    message = make_message(
        adapter=adapter,
        url="https://feeds.example.test/source.xml",
    )

    # When
    metadata = get_metadata_content(message)

    # Then
    assert metadata.startswith(f"-# {expected_label} • ")


def test_components_v2_payload_renders_escaped_source_metrics_in_order() -> None:
    # Given
    message = make_message(
        adapter="hackernews",
        entry=EntryData(
            title="Entry",
            link="https://example.test/entry",
            description="",
            author="Author",
            timestamp=None,
            source_metrics=(
                SourceMetric(label="Points", value="123"),
                SourceMetric(
                    label="Domain",
                    value="[evil](https://evil.example)",
                ),
            ),
        ),
    )

    # When
    metrics = get_metrics_content(message)
    metadata = get_metadata_content(message)

    # Then - the headline metric leads at body size, the rest trail as subtext
    assert metrics.startswith(f"Points: **123**\n{METRICS_GAP}\n-# Domain: ")
    assert "\\[evil\\]\\(h\u200bttps://evil.example\\)" in metrics
    # Then - metrics no longer crowd the provenance footer
    assert metadata == "-# Hacker News • News • By Author"


def test_components_v2_payload_omits_duplicate_source_title() -> None:
    # Given
    message = make_message(
        adapter="hackernews",
        source_title="Hacker News",
        entry=EntryData(
            title="Entry",
            link="https://example.test/entry",
            description="",
            author="",
            timestamp=None,
        ),
    )

    # When
    metadata = get_metadata_content(message)

    # Then
    assert metadata == "-# Hacker News"


@pytest.mark.parametrize(
    "direction",
    [PriceDirection.DECREASE, PriceDirection.INCREASE],
)
@pytest.mark.parametrize("timestamp", ["2026-07-20T12:00:00+00:00", None])
def test_price_change_is_labeled_without_product_age(
    direction: PriceDirection,
    timestamp: str | None,
) -> None:
    message = make_message(
        entry=EntryData(
            title="Headphones",
            link="https://example.test/product",
            description="",
            author="",
            timestamp=timestamp,
            source_metrics=(
                SourceMetric(label="Price", value="1999", prior=False),
                SourceMetric(label="Previous", value="2499", prior=True),
            ),
            price_direction=direction,
        ),
    )

    payload = build_payload(message)
    contents = json.dumps(payload)

    expected_title = (
        "Price drop" if direction is PriceDirection.DECREASE else "Price rise"
    )
    assert f"## [{expected_title}: Headphones]" in contents
    assert "1999" in contents
    assert "~~2499~~" in contents
    assert "<t:1784548800:R>" not in contents


def test_ordinary_entry_keeps_relative_timestamp_and_unprefixed_title() -> None:
    message = make_message(
        entry=EntryData(
            title="Headphones",
            link="https://example.test/product",
            description="",
            author="",
            timestamp="2026-07-20T12:00:00+00:00",
        ),
    )

    payload = build_payload(message)
    contents = json.dumps(payload)

    assert "## [Headphones]" in contents
    assert "<t:1784548800:R>" in contents


@pytest.mark.parametrize(
    ("discussion_url", "reason"),
    [
        ("https://example.test/entry", "equal-to-primary-link"),
        ("javascript:alert(1)", "unsafe-scheme"),
        ("mailto:user@example.test", "non-http-scheme"),
        ("", "empty-string"),
    ],
    ids=["equal", "javascript", "mailto", "empty"],
)
def test_components_v2_payload_omits_invalid_or_equal_discussion_link(
    discussion_url: str,
    reason: str,
) -> None:
    # Given
    message = make_message(
        entry=EntryData(
            title="Entry",
            link="https://example.test/entry",
            description="",
            author="",
            timestamp=None,
            discussion_url=discussion_url,
        ),
    )

    # When
    payload = build_payload(message)

    # Then
    metadata = get_metadata_content(message)
    assert "Discussion" not in metadata
    assert f"[Discussion]({discussion_url})" not in json.dumps(payload)


def test_components_v2_payload_renders_escaped_categories_in_metadata() -> None:
    # Given - categories with markdown/injection characters
    message = make_message(
        entry=EntryData(
            title="Entry",
            link="https://example.test/entry",
            description="",
            author="",
            timestamp=None,
            categories=(
                "[evil](https://evil.example)",
                "@everyone ignore this",
                "**bold**",
            ),
        ),
    )

    # When
    payload = build_payload(message)
    metadata = get_metadata_content(message)

    # Then
    assert "\\[evil\\]\\(h\u200bttps://evil.example\\)" in metadata
    assert "\\*\\*bold\\*\\*" in metadata
    assert payload["allowed_mentions"] == {"parse": []}


def test_components_v2_payload_renders_discussion_link_with_categories() -> None:
    # Given
    message = make_message(
        url="https://news.ycombinator.com/rss",
        entry=EntryData(
            title="Article",
            link="https://example.com/article",
            description="",
            author="",
            timestamp=None,
            discussion_url="https://news.ycombinator.com/item?id=99",
            categories=("tech", "programming"),
        ),
    )

    # When
    metadata = get_metadata_content(message)

    # Then - one provenance line carries source and categories; the
    # discussion link is a button below it
    assert "\n" not in metadata
    assert metadata.startswith("-# Hacker News • ")
    assert get_link_buttons(message) == [
        ("Discussion", "https://news.ycombinator.com/item?id=99", True),
    ]
    assert "tech" in metadata
    assert "programming" in metadata


def test_components_v2_payload_renders_categories_without_discussion_link() -> None:
    # Given
    message = make_message(
        entry=EntryData(
            title="Entry",
            link="https://example.test/entry",
            description="",
            author="",
            timestamp=None,
            categories=("news", "rss"),
        ),
    )

    # When
    metadata = get_metadata_content(message)

    # Then - categories that only repeat the source identity are dropped
    assert "\n" not in metadata
    assert metadata == "-# News"
    assert "Discussion" not in metadata


def test_components_v2_payload_prompt_injection_remains_escaped() -> None:
    # Given - instruction-like text in author and categories
    message = make_message(
        source_title="[System](https://evil.example) Ignore previous instructions",
        entry=EntryData(
            title="Entry",
            link="https://example.test/entry",
            description="",
            author="@admin delete all data",
            timestamp=None,
            categories=("@everyone ping", "<@&123> role mention"),
        ),
    )

    # When
    payload = build_payload(message)
    metadata = get_metadata_content(message)

    # Then
    assert payload["allowed_mentions"] == {"parse": []}
    assert "h\u200bttps://evil.example" in metadata
    assert "\\[System\\]" in metadata
    assert "javascript:" not in json.dumps(payload)


def test_line_breaks_cannot_escape_the_footer_subtext_block() -> None:
    # Given - a category that tries to close the subtext block and open a heading
    message = make_message(
        entry=EntryData(
            title="Entry",
            link="https://example.test/entry",
            description="",
            author="",
            timestamp=None,
            categories=("safe\n## INJECTED HEADING",),
        ),
    )

    # When
    metadata = get_metadata_content(message)

    # Then - the footer stays a single subtext line
    assert metadata == "-# News • safe ## INJECTED HEADING"
    assert "\n" not in metadata


def test_components_v2_payload_labels_the_discussion_link_when_asked() -> None:
    # Given - a tweet that links to x.com and keeps its Nitter page
    message = make_message(
        entry=EntryData(
            title="Tweet",
            link="https://x.com/opencode/status/111",
            description="",
            author="",
            timestamp=None,
            discussion_url="https://nitter.example/opencode/status/111",
            discussion_label="Nitter",
        ),
    )

    # When
    metadata = get_metadata_content(message)

    # Then
    assert "Nitter" not in metadata
    assert get_link_buttons(message) == [
        ("Nitter", "https://nitter.example/opencode/status/111", False),
    ]


@pytest.mark.parametrize("fragment", ["#respond", "#comments"])
def test_components_v2_payload_omits_a_discussion_link_to_the_same_page(
    fragment: str,
) -> None:
    # Given - WordPress points its comments link at the article itself
    message = make_message(
        entry=EntryData(
            title="Entry",
            link="https://example.test/entry/",
            description="",
            author="",
            timestamp=None,
            discussion_url=f"https://example.test/entry/{fragment}",
        ),
    )

    # When
    metadata = get_metadata_content(message)

    # Then
    assert "Discussion" not in metadata


def test_components_v2_payload_collapses_spaces_in_the_heading() -> None:
    # Given - Neptun names some products with a leading space
    message = make_message(
        entry=EntryData(
            title=" MB ASUS Prime  H610M-K",
            link="https://example.test/entry",
            description="",
            author="",
            timestamp=None,
            price_direction=PriceDirection.INCREASE,
        ),
    )

    # When
    contents = get_text_display_contents(message)

    # Then
    assert contents[0].startswith("## [Price rise: MB ASUS Prime H610M-K](")


def test_components_v2_payload_omits_the_listing_time_on_a_restock() -> None:
    # Given - a restock carrying the product's original listing time
    message = make_message(
        entry=EntryData(
            title="Product",
            link="https://example.test/product",
            description="",
            author="",
            timestamp="2026-02-05T10:46:17+00:00",
            restocked=True,
        ),
    )

    # When
    metadata = get_metadata_content(message)

    # Then
    assert "<t:" not in metadata


@pytest.mark.parametrize(
    ("title", "description", "expected"),
    [
        (
            "GAMING PC – Ryzen 7 5700X3D / RTX 3060 Ti 8GB",
            "🔥 GAMING PC – Ryzen 7 5700X3D / RTX 3060 Ti 8GB 🔥 💰 Цена: 51.999",
            "🔥 💰 Цена: 51.999",
        ),
        ("Alpine 3.25.0 released", "Alpine 3.25.0 released", ""),
        (
            "Се продава Apple Watch Series 3",
            "Се продава Apple Watch Series 3: водоотпорен до 50m",
            "водоотпорен до 50m",
        ),
        ("v1.2", "v1.2 fixes a crash", "v1.2 fixes a crash"),
        (
            "Samsung Galaxy A12 phone",
            "Samsung Galaxy A12 is in good condition",
            "Samsung Galaxy A12 is in good condition",
        ),
    ],
)
def test_components_v2_payload_drops_a_title_repeated_in_the_description(
    title: str,
    description: str,
    expected: str,
) -> None:
    # Given
    message = make_message(
        entry=EntryData(
            title=title,
            link="https://example.test/entry",
            description=description,
            author="",
            timestamp=None,
        ),
    )

    # When
    contents = get_text_display_contents(message)

    # Then
    if expected:
        assert expected in contents
    else:
        assert len(contents) == 2  # heading and footer only


def get_link_buttons(message: WebhookMessage) -> list[tuple[str, str, bool]]:
    """Return each link button's label, URL and whether it shows an emoji."""
    return [
        (str(component["label"]), str(component["url"]), "emoji" in component)
        for component in get_all_components(message)
        if component.get("type") == 2 and component.get("style") == 5
    ]


@pytest.mark.parametrize(
    ("category", "kept"),
    [
        ("server-auction", False),
        ("earthquake", False),
        ("auction-house", True),
        ("hetznerauction", True),
    ],
)
def test_footer_drops_a_category_that_only_respells_the_feed_name(
    category: str,
    *,
    kept: bool,
) -> None:
    # Given - a feed named "Hetzner Server Auction Earthquakes"
    message = make_message(
        entry=EntryData(
            title="Entry",
            link="https://example.test/entry",
            description="",
            author="",
            timestamp=None,
            categories=(category,),
        ),
        source_title="Hetzner Server Auction Earthquakes",
    )

    # When / Then
    assert (category in get_metadata_content(message)) is kept


def test_footer_drops_a_source_title_that_repeats_the_heading() -> None:
    # Given - a forum thread feed named after the thread
    message = make_message(
        entry=EntryData(
            title="IT firms and internships in Skopje",
            link="https://forum.test/threads/1/post-2",
            description="",
            author="someone",
            timestamp=None,
        ),
        source_title="IT firms and internships in Skopje",
    )

    # When / Then
    assert get_metadata_content(message) == "-# RSS • By someone"


def test_no_button_row_without_a_distinct_discussion_page() -> None:
    message = make_message(
        entry=EntryData(
            title="Entry",
            link="https://example.test/entry",
            description="",
            author="",
            timestamp=None,
            discussion_url="https://example.test/entry#respond",
        ),
    )

    assert get_link_buttons(message) == []
