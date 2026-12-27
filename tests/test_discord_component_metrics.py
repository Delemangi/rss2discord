from dataclasses import replace

import pytest

from rss2discord.discord.card_spec import (
    MAX_METRICS_CHARACTERS,
    MAX_RENDERED_METRICS,
    METRICS_GAP,
)
from rss2discord.discord.client import WebhookMessage
from rss2discord.models import (
    EntryData,
    PriceDirection,
    PriceHistoryWindow,
    SourceMetric,
)
from tests.discord_components_helpers import (
    get_child_contents,
    get_container_children,
    get_metrics_content,
    get_text_display_contents,
    make_message,
)


def _with_metrics(*metrics: SourceMetric) -> WebhookMessage:
    message = make_message()
    return replace(
        message,
        entry=replace(
            message.entry,
            description="",
            author="",
            timestamp=None,
            source_metrics=metrics,
        ),
    )


def test_metrics_lead_with_headline_and_group_supporting_values() -> None:
    # Given
    message = _with_metrics(
        SourceMetric(label="Price", value="7.990 ден."),
        SourceMetric(label="Stock", value="3"),
        SourceMetric(label="Installments", value="12 × 5.749 ден."),
    )

    # When
    metrics = get_metrics_content(message)

    # Then - first metric at body size, related details share one subtext line
    assert metrics == (
        f"Price: **7.990 ден.**\n{METRICS_GAP}\n"
        "-# Stock: 3 · Installments: 12 × 5.749 ден."
    )


def test_dense_alert_groups_related_details_on_one_line() -> None:
    # Given - the shape a Neksio price alert actually emits
    message = _with_metrics(
        SourceMetric(label="Price", value="11.450 ден."),
        SourceMetric(label="Previous", value="9.990 ден.", prior=True),
        SourceMetric(label="Original", value="13.990 ден."),
        SourceMetric(label="Product code", value="KF560C36-32"),
        SourceMetric(label="Manufacturer", value="Kingston"),
        SourceMetric(label="Stock", value="7"),
    )

    # When
    metrics = get_metrics_content(message)

    # Then - one detail line, so the card stays scannable
    assert metrics == (
        "Price: **11.450 ден.** ~~9.990 ден.~~\n"
        f"{METRICS_GAP}\n"
        "-# List price: 13.990 ден. · Product code: KF560C36-32 · "
        "Manufacturer: Kingston · Stock: 7"
    )


def test_metrics_gap_is_a_blank_subtext_line() -> None:
    # Given - the gap is invisible on screen and in source, so a stray edit that
    # drops the character would go unnoticed without an explicit check

    # Then - a subtext prefix carrying nothing but a zero-width space
    assert METRICS_GAP == "-# \u200b"
    assert METRICS_GAP.strip("-# ") == "\u200b"


def test_no_gap_without_supporting_metrics() -> None:
    # Given - a headline and nothing to separate it from
    message = _with_metrics(SourceMetric(label="Price", value="7.990 ден."))

    # When
    metrics = get_metrics_content(message)

    # Then - the gap must not leave a blank line hanging off the end
    assert metrics == "Price: **7.990 ден.**"
    assert METRICS_GAP not in metrics


def test_gap_is_not_charged_against_the_supporting_metrics() -> None:
    # Given - the densest shape any transport emits
    message = _with_metrics(
        SourceMetric(label="Price", value="11.450 ден."),
        SourceMetric(label="Previous", value="9.990 ден.", prior=True),
        SourceMetric(label="Original", value="13.990 ден."),
        SourceMetric(label="Product code", value="KF560C36-32"),
        SourceMetric(label="Manufacturer", value="Kingston"),
        SourceMetric(label="Stock", value="7"),
    )

    # When
    metrics = get_metrics_content(message)

    # Then - reserving the gap up front must not push a real detail out
    assert METRICS_GAP in metrics
    assert "Stock: 7" in metrics
    assert len(metrics) <= MAX_METRICS_CHARACTERS


def test_gap_reservation_keeps_the_block_inside_its_budget() -> None:
    # Given - supporting lines sized so a fifth one fits only if the gap's own
    # characters go unreserved, which would overrun the block by a single line
    message = _with_metrics(
        SourceMetric(label="P", value="1"),
        *(SourceMetric(label="L" * 40, value="V" * 54) for _ in range(5)),
    )

    # When
    metrics = get_metrics_content(message)

    # Then - the gap is paid for up front, so the block cannot overrun
    assert METRICS_GAP in metrics
    assert len(metrics) <= MAX_METRICS_CHARACTERS


def test_metrics_render_outside_the_provenance_footer() -> None:
    # Given
    message = _with_metrics(SourceMetric(label="Price", value="7.990 ден."))

    # When
    contents = get_text_display_contents(message)

    # Then - metrics sit in the body; the footer carries provenance only
    assert contents == [
        "## [Entry](https://example.test/entry)",
        "Price: **7.990 ден.**",
        "-# News",
    ]


def test_prior_metric_renders_struck_through_beside_the_headline() -> None:
    # Given
    message = _with_metrics(
        SourceMetric(label="Price", value="7.990 ден."),
        SourceMetric(label="Previous", value="9.490 ден.", prior=True),
        SourceMetric(label="Original", value="10.990 ден."),
    )

    # When
    metrics = get_metrics_content(message)

    # Then - the strike-through says "was", so the prior label is dropped, and
    # the prior value does not also appear in the supporting line
    assert metrics == (
        f"Price: **7.990 ден.** ~~9.490 ден.~~\n{METRICS_GAP}\n-# List price: 10.990 ден."
    )


def test_prior_metric_is_the_only_one_promoted_beside_the_headline() -> None:
    # Given - two metrics claim prior; only the first may take the slot
    message = _with_metrics(
        SourceMetric(label="Price", value="5"),
        SourceMetric(label="Previous", value="9", prior=True),
        SourceMetric(label="Original", value="12", prior=True),
    )

    # When
    metrics = get_metrics_content(message)

    # Then
    assert metrics == f"Price: **5** ~~9~~\n{METRICS_GAP}\n-# List price: 12"


def test_prior_flag_on_the_headline_metric_is_ignored() -> None:
    # Given - the first metric is the headline; it cannot supersede itself
    message = _with_metrics(
        SourceMetric(label="Price", value="5", prior=True),
        SourceMetric(label="Stock", value="2"),
    )

    # When
    metrics = get_metrics_content(message)

    # Then
    assert metrics == f"Price: **5**\n{METRICS_GAP}\n-# Stock: 2"


def test_prior_flag_on_the_headline_does_not_rename_a_reference_price() -> None:
    # Given - the headline cannot show a strike-through for itself
    message = _with_metrics(
        SourceMetric(label="Price", value="5", prior=True),
        SourceMetric(label="Original", value="12"),
    )

    # When
    metrics = get_metrics_content(message)

    # Then - without a visible previous price, the source label is kept
    assert metrics == f"Price: **5**\n{METRICS_GAP}\n-# Original: 12"


def test_prior_metric_without_a_value_leaves_no_empty_strike_through() -> None:
    # Given - a superseded figure the source never supplied
    message = _with_metrics(
        SourceMetric(label="Price", value="7.990 ден."),
        SourceMetric(label="Previous", value="", prior=True),
    )

    # When
    metrics = get_metrics_content(message)

    # Then - an empty strike-through would render as literal tildes
    assert metrics == "Price: **7.990 ден.**"


def test_unlabelled_metric_renders_as_a_bare_value() -> None:
    # Given - no shipped source emits one, but the model permits it
    message = _with_metrics(
        SourceMetric(label="Points", value="482"),
        SourceMetric(label="", value="example.com"),
    )

    # When
    metrics = get_metrics_content(message)

    # Then - no stray colon where there is nothing to label
    assert metrics == f"Points: **482**\n{METRICS_GAP}\n-# example.com"


def test_unlabelled_headline_metric_renders_without_a_colon() -> None:
    # Given
    message = _with_metrics(SourceMetric(label="", value="482"))

    # When
    metrics = get_metrics_content(message)

    # Then
    assert metrics == "**482**"


def test_valueless_metric_renders_as_a_bare_label() -> None:
    # Given - a detail the source names but never measures
    message = _with_metrics(
        SourceMetric(label="Price", value="10"),
        SourceMetric(label="Stock", value=""),
    )

    # When
    metrics = get_metrics_content(message)

    # Then - no colon left dangling in front of nothing
    assert metrics == f"Price: **10**\n{METRICS_GAP}\n-# Stock"


def test_metrics_beyond_the_render_cap_are_dropped() -> None:
    # Given - more metrics than the card will consider
    message = _with_metrics(
        *(
            SourceMetric(label=f"L{index}", value=str(index))
            for index in range(MAX_RENDERED_METRICS + 4)
        ),
    )

    # When
    metrics = get_metrics_content(message)

    # Then - the cap holds and the overflow leaves no empty line behind
    assert len(metrics.splitlines()) == 3
    assert f"L{MAX_RENDERED_METRICS - 1}" in metrics
    assert f"L{MAX_RENDERED_METRICS + 3}" not in metrics
    assert all(metrics.splitlines())


def test_metrics_budget_keeps_grouped_details_inside_the_block() -> None:
    # Given - several long details grouped onto one line
    message = _with_metrics(
        SourceMetric(label="P", value="1"),
        *(SourceMetric(label="L" * 40, value="V" * 60) for _ in range(4)),
        SourceMetric(label="X" * 48, value="Y" * 64),
        SourceMetric(label="Stock", value="7"),
    )

    # When
    metrics = get_metrics_content(message)
    lines = metrics.splitlines()

    # Then - the block stays inside its budget and the short detail survives
    assert len(metrics) <= MAX_METRICS_CHARACTERS
    assert lines[0] == "P: **1**"
    assert "Stock: 7" in lines[-1]


def test_render_cap_clears_the_densest_shipped_producer() -> None:
    # Given - the most metrics any transport emits at once, from the Neptun and
    # Neksio price alerts: price, previous, original and three product details.
    densest = 6
    message = _with_metrics(
        *(
            SourceMetric(label=f"L{index}", value=str(index))
            for index in range(densest)
        ),
    )

    # When
    metrics = get_metrics_content(message)

    # Then - nothing a real producer emits is silently dropped
    assert densest <= MAX_RENDERED_METRICS
    for index in range(densest):
        assert f"L{index}" in metrics


def test_entry_without_metrics_renders_no_metrics_block() -> None:
    # Given
    message = _with_metrics()

    # When
    contents = get_text_display_contents(message)

    # Then
    assert contents == ["## [Entry](https://example.test/entry)", "-# News"]


def test_description_moves_below_the_section_when_metrics_take_the_thumbnail_row() -> (
    None
):
    # Given - an image, metrics and a description all at once
    message = make_message(
        entry=EntryData(
            title="Entry",
            link="https://example.test/entry",
            description="Description",
            author="",
            timestamp=None,
            image_url="https://example.test/image.png",
            source_metrics=(SourceMetric(label="Price", value="5"),),
        ),
    )

    # When
    children = get_container_children(message)

    # Then - the section keeps title and metrics beside the thumbnail, and the
    # description drops below it to use the container's full width
    section = children[0]
    assert section["type"] == 9
    assert get_child_contents(section) == [
        "## [Entry](https://example.test/entry)",
        "Price: **5**",
    ]
    assert children[1] == {"content": "Description", "type": 10}


def test_description_stays_beside_the_thumbnail_when_there_are_no_metrics() -> None:
    # Given - an image and a description but nothing to measure
    message = make_message(
        entry=EntryData(
            title="Entry",
            link="https://example.test/entry",
            description="Description",
            author="",
            timestamp=None,
            image_url="https://example.test/image.png",
        ),
    )

    # When
    children = get_container_children(message)

    # Then - the space next to the thumbnail is not left empty
    section = children[0]
    assert get_child_contents(section) == [
        "## [Entry](https://example.test/entry)",
        "Description",
    ]


def test_metric_markdown_stays_escaped_inside_the_headline_emphasis() -> None:
    # Given - values carrying the very characters that delimit the emphasis
    message = _with_metrics(
        SourceMetric(label="Pri**ce", value="7**990"),
        SourceMetric(label="Prev", value="9~~490", prior=True),
    )

    # When
    metrics = get_metrics_content(message)

    # Then - escaping keeps the bold and strike-through delimiters unambiguous
    assert metrics == "Pri\\*\\*ce: **7\\*\\*990** ~~9\\~\\~490~~"


def test_line_breaks_cannot_escape_the_metrics_subtext_block() -> None:
    # Given - a value carrying a newline and a heading marker
    message = _with_metrics(
        SourceMetric(label="Price", value="10"),
        SourceMetric(label="X", value="a\n# INJECTED HEADING"),
    )

    # When
    metrics = get_metrics_content(message)

    # Then - only the block's own break survives, so no heading can open
    assert metrics == f"Price: **10**\n{METRICS_GAP}\n-# X: a # INJECTED HEADING"


def test_blank_metric_emits_no_empty_text_display() -> None:
    # Given - a metric with neither label nor value
    message = _with_metrics(SourceMetric(label="", value=""))

    # When
    contents = get_text_display_contents(message)

    # Then - Discord rejects an empty Text Display, so none is produced
    assert contents == ["## [Entry](https://example.test/entry)", "-# News"]
    assert all(contents)


def test_clipped_metric_value_is_marked_as_truncated() -> None:
    # Given - a value past the per-metric ceiling
    message = _with_metrics(SourceMetric(label="Price", value="1234567890" * 10))

    # When
    metrics = get_metrics_content(message)

    # Then - a cut value must not read as a complete one
    assert metrics.endswith("…**")


def test_blank_headline_metric_leaves_no_leading_newline() -> None:
    # Given - a blank headline metric alongside a real supporting one
    message = _with_metrics(
        SourceMetric(label="", value=""),
        SourceMetric(label="A", value="B"),
    )

    # When
    metrics = get_metrics_content(message)

    # Then - the block must not open on a bare newline
    assert metrics == "-# A: B"


def test_low_value_provider_fields_are_not_rendered() -> None:
    # Given - fields that add no decision value for a normal reader
    message = _with_metrics(
        SourceMetric(label="Price", value="80 ден."),
        SourceMetric(label="Views", value="1,234"),
        SourceMetric(label="Expires", value="2026-12-10"),
        SourceMetric(label="Online", value="Available"),
        SourceMetric(label="Domain", value="i.redd.it"),
        SourceMetric(label="Stock", value="7"),
    )

    # When
    metrics = get_metrics_content(message)

    # Then - only the useful stock detail remains
    assert "Stock: 7" in metrics
    assert all(
        value not in metrics for value in ("Views:", "Expires:", "Online:", "i.redd.it")
    )


def test_default_stock_and_title_duplicates_are_not_rendered() -> None:
    # Given - a title already naming the manufacturer, plus routine availability
    message = make_message(
        entry=EntryData(
            title="Kingston Fury Beast 32GB DDR5",
            link="https://example.test/item",
            description="",
            author="",
            timestamp=None,
            source_metrics=(
                SourceMetric("Price", "11.450 ден."),
                SourceMetric("Manufacturer", "Kingston"),
                SourceMetric("Stock", "In stock"),
            ),
        ),
    )

    # When
    metrics = get_metrics_content(message)

    # Then - neither the repeated manufacturer nor the default stock is shown
    assert metrics == "Price: **11.450 ден.**"


def test_unavailable_online_state_is_still_rendered() -> None:
    # Given - an availability signal that matters
    message = _with_metrics(
        SourceMetric(label="Price", value="80 ден."),
        SourceMetric(label="Online", value="Unavailable"),
    )

    # When
    metrics = get_metrics_content(message)

    # Then
    assert "Online: Unavailable" in metrics


def test_discount_badges_headline_for_discovery_cards() -> None:
    # Given - a product card with an original price and a discount
    message = make_message(
        entry=EntryData(
            title="Item",
            link="https://example.test/item",
            description="",
            author="",
            timestamp=None,
            source_metrics=(
                SourceMetric("Price", "80 ден."),
                SourceMetric("Original", "100 ден."),
            ),
            discount_percentage="20.0%",
        ),
    )

    # When
    metrics = get_metrics_content(message)

    # Then - the discount is prominent in the headline and the old price is
    # struck through beside it instead of taking a supporting line
    assert metrics == "Price: **80 ден.** ~~100 ден.~~ · **20% off list**"
    assert "Discount:" not in metrics


def test_discount_stays_supporting_for_price_change_cards() -> None:
    # Given - a price drop alert that also carries a discount versus original
    message = make_message(
        entry=EntryData(
            title="Item",
            link="https://example.test/item",
            description="",
            author="",
            timestamp=None,
            source_metrics=(
                SourceMetric("Price", "80 ден."),
                SourceMetric("Previous", "90 ден.", prior=True),
                SourceMetric("Original", "100 ден."),
            ),
            price_change_percentage="-10.0%",
            discount_percentage="20.0%",
        ),
    )

    # When
    metrics = get_metrics_content(message)

    # Then - the headline carries the price move only, while Change and Discount
    # are labeled so the two percentages cannot be confused
    assert "Price: **80 ден.** ~~90 ден.~~" in metrics
    assert "Change: -10.0%" in metrics
    assert "Discount: 20% off list" in metrics


def test_discount_badge_formats_whole_and_fractional_percentages() -> None:
    # Given - a discovery card for each discount shape
    cases = [
        ("20.0%", "20% off list"),
        ("24.6%", "24.6% off list"),
        ("5.00%", "5% off list"),
        ("35.0%", "35% off list"),
    ]

    for discount, expected_badge in cases:
        message = make_message(
            entry=EntryData(
                title="Item",
                link="https://example.test/item",
                description="",
                author="",
                timestamp=None,
                source_metrics=(SourceMetric("Price", "80 ден."),),
                discount_percentage=discount,
            ),
        )

        # When
        metrics = get_metrics_content(message)

        # Then - whole values read cleanly, fractional values keep precision
        assert f"**{expected_badge}**" in metrics


def test_period_low_badges_headline_for_price_drop() -> None:
    # Given - a price drop that is also the period low
    message = make_message(
        entry=EntryData(
            title="Item",
            link="https://example.test/item",
            description="",
            author="",
            timestamp=None,
            source_metrics=(
                SourceMetric("Price", "80 ден."),
                SourceMetric("Previous", "90 ден.", prior=True),
            ),
            price_change_percentage="-11.1%",
            price_direction=PriceDirection.DECREASE,
            price_period_low="80 ден.",
            price_period_high="120 ден.",
            price_is_period_low=True,
        ),
    )

    # When
    metrics = get_metrics_content(message)

    # Then - the low is prominent in the headline and not duplicated below
    assert metrics == (
        "Price: **80 ден.** ~~90 ден.~~ · **30-day low**\n"
        f"{METRICS_GAP}\n"
        "-# Change: -11.1%"
    )
    assert "30-day range" not in metrics


def test_period_range_supports_price_drop_not_at_low() -> None:
    # Given - a price drop with room left in the period window
    message = make_message(
        entry=EntryData(
            title="Item",
            link="https://example.test/item",
            description="",
            author="",
            timestamp=None,
            source_metrics=(
                SourceMetric("Price", "85 ден."),
                SourceMetric("Previous", "90 ден.", prior=True),
            ),
            price_change_percentage="-5.6%",
            price_direction=PriceDirection.DECREASE,
            price_period_low="80 ден.",
            price_period_high="120 ден.",
            price_is_period_low=False,
        ),
    )

    # When
    metrics = get_metrics_content(message)

    # Then - the range is compact context that does not steal the headline
    assert "Price: **85 ден.** ~~90 ден.~~" in metrics
    assert "-# Change: -5.6%" in metrics
    assert "-# 30-day range: 80 ден. – 120 ден." in metrics
    assert "**30-day low**" not in metrics


def test_period_low_badge_not_shown_for_price_rise() -> None:
    # Given - a price rise that happens to sit at the numeric period low
    message = make_message(
        entry=EntryData(
            title="Item",
            link="https://example.test/item",
            description="",
            author="",
            timestamp=None,
            source_metrics=(
                SourceMetric("Price", "80 ден."),
                SourceMetric("Previous", "70 ден.", prior=True),
            ),
            price_change_percentage="+14.3%",
            price_direction=PriceDirection.INCREASE,
            price_period_low="80 ден.",
            price_period_high="120 ден.",
            price_is_period_low=True,
        ),
    )

    # When
    metrics = get_metrics_content(message)

    # Then - the direction gate keeps the badge off increases
    assert "**30-day low**" not in metrics
    assert "30-day range" not in metrics


def test_period_range_skipped_when_values_missing_or_equal() -> None:
    # Given - a price drop that lacks a usable range
    cases: tuple[tuple[str | None, str | None], ...] = (
        (None, "120 ден."),
        ("80 ден.", None),
        ("100 ден.", "100 ден."),
    )

    for low, high in cases:
        message = make_message(
            entry=EntryData(
                title="Item",
                link="https://example.test/item",
                description="",
                author="",
                timestamp=None,
                source_metrics=(SourceMetric("Price", "90 ден."),),
                price_change_percentage="-10.0%",
                price_is_period_low=False,
                price_period_low=low,
                price_period_high=high,
            ),
        )

        # When
        metrics = get_metrics_content(message)

        # Then - the range line is omitted rather than rendered incompletely
        assert "30-day range" not in metrics


def test_discount_stays_supporting_when_period_low_badges_headline() -> None:
    # Given - a price drop that is the period low and also discounted from original
    message = make_message(
        entry=EntryData(
            title="Item",
            link="https://example.test/item",
            description="",
            author="",
            timestamp=None,
            source_metrics=(
                SourceMetric("Price", "80 ден."),
                SourceMetric("Previous", "90 ден.", prior=True),
                SourceMetric("Original", "100 ден."),
            ),
            price_change_percentage="-11.1%",
            discount_percentage="20.0%",
            price_direction=PriceDirection.DECREASE,
            price_period_low="80 ден.",
            price_period_high="120 ден.",
            price_is_period_low=True,
        ),
    )

    # When
    metrics = get_metrics_content(message)

    # Then - the low owns the headline; discount and change share the next line
    assert "Price: **80 ден.** ~~90 ден.~~ · **30-day low**" in metrics
    assert "Change: -11.1%" in metrics
    assert "Discount: 20% off list" in metrics
    assert "30-day range" not in metrics


def test_discovery_card_ignores_history_fields() -> None:
    # Given - a discovery product card that happens to carry history context
    message = make_message(
        entry=EntryData(
            title="Item",
            link="https://example.test/item",
            description="",
            author="",
            timestamp=None,
            source_metrics=(
                SourceMetric("Price", "80 ден."),
                SourceMetric("Original", "100 ден."),
            ),
            discount_percentage="20.0%",
            price_period_low="80 ден.",
            price_period_high="120 ден.",
            price_is_period_low=True,
        ),
    )

    # When
    metrics = get_metrics_content(message)

    # Then - discovery cards keep the discount headline with the old price struck
    assert metrics == "Price: **80 ден.** ~~100 ден.~~ · **20% off list**"
    assert "30-day low" not in metrics
    assert "30-day range" not in metrics


def test_period_low_badge_uses_price_period_days() -> None:
    # Given - a price drop with a non-default history window
    message = make_message(
        entry=EntryData(
            title="Item",
            link="https://example.test/item",
            description="",
            author="",
            timestamp=None,
            source_metrics=(SourceMetric("Price", "80 ден."),),
            price_change_percentage="-10.0%",
            price_direction=PriceDirection.DECREASE,
            price_period_days=7,
            price_period_low="80 ден.",
            price_period_high="120 ден.",
            price_is_period_low=True,
        ),
    )

    # When
    metrics = get_metrics_content(message)

    # Then - the badge reflects the configured window length
    assert "**7-day low**" in metrics
    assert "30-day low" not in metrics


def test_period_low_falls_back_to_percentage_sign_when_direction_missing() -> None:
    # Given - a price drop with no explicit direction field
    message = make_message(
        entry=EntryData(
            title="Item",
            link="https://example.test/item",
            description="",
            author="",
            timestamp=None,
            source_metrics=(SourceMetric("Price", "80 ден."),),
            price_change_percentage="-10.0%",
            price_direction=None,
            price_period_low="80 ден.",
            price_period_high="120 ден.",
            price_is_period_low=True,
        ),
    )

    # When
    metrics = get_metrics_content(message)

    # Then - the negative percentage is enough to gate the badge on
    assert "**30-day low**" in metrics


def test_period_low_suppressed_by_positive_percentage_without_direction() -> None:
    # Given - a price rise with no explicit direction field
    message = make_message(
        entry=EntryData(
            title="Item",
            link="https://example.test/item",
            description="",
            author="",
            timestamp=None,
            source_metrics=(SourceMetric("Price", "80 ден."),),
            price_change_percentage="+10.0%",
            price_direction=None,
            price_period_low="80 ден.",
            price_period_high="120 ден.",
            price_is_period_low=True,
        ),
    )

    # When
    metrics = get_metrics_content(message)

    # Then - the positive percentage keeps the badge off
    assert "**30-day low**" not in metrics


def test_history_line_includes_record_low_date_and_last_cheap() -> None:
    # Given - a normal price move with durable history timestamps
    record_low_at = 1_700_000_000
    last_cheap_at = 1_710_000_000
    message = make_message(
        entry=EntryData(
            title="Item",
            link="https://example.test/item",
            description="",
            author="",
            timestamp=None,
            source_metrics=(SourceMetric("Price", "90 ден."),),
            price_change_percentage="-10.0%",
            price_direction=PriceDirection.DECREASE,
            price_history=(
                PriceHistoryWindow(30, "30-day", "100 ден.", "120 ден.", False),
                PriceHistoryWindow(
                    None,
                    "all-time",
                    "70 ден.",
                    "120 ден.",
                    False,
                    low_observed_at=record_low_at,
                ),
            ),
            price_last_cheap_at=last_cheap_at,
        ),
    )

    # When
    metrics = get_metrics_content(message)

    # Then - the record-low date and last matching price are both available
    assert f"All-time low: 70 ден. · <t:{record_low_at}:R>" in metrics
    assert f"Last this cheap: <t:{last_cheap_at}:R>" in metrics


def test_dense_producer_metrics_do_not_hide_the_oldest_low() -> None:
    # Given - a real dense price card plus history windows appended after it
    message = make_message(
        entry=EntryData(
            title="Kingston FURY Beast 32GB DDR5",
            link="https://example.test/item",
            description="",
            author="",
            timestamp=None,
            source_metrics=(
                SourceMetric("Price", "11.450 den"),
                SourceMetric("Previous", "12.450 den", prior=True),
                SourceMetric("Original", "13.990 den"),
                SourceMetric("Product code", "KF560C36-32"),
                SourceMetric("Manufacturer", "Kingston"),
                SourceMetric("Stock", "7"),
            ),
            price_change_percentage="-8.0%",
            price_direction=PriceDirection.DECREASE,
            discount_percentage="18.2%",
            price_history=(
                PriceHistoryWindow(30, "30-day", "11.450 den", "13.990 den", True),
                PriceHistoryWindow(90, "90-day", "10.990 den", "14.500 den", False),
                PriceHistoryWindow(180, "6-month", "10.500 den", "15.000 den", False),
                PriceHistoryWindow(None, "all-time", "10.500 den", "15.000 den", False),
            ),
        ),
    )

    # When
    metrics = get_metrics_content(message)

    # Then - the oldest reference low survives the catalog details
    assert "**30-day low**" in metrics
    assert "90-day low: 10.990 den" in metrics
    assert "All-time low: 10.500 den" in metrics
    assert "Change: -8.0% · Discount: 18.2% off list" in metrics
    assert "Product code: KF560C36-32" in metrics
    assert len(metrics) <= MAX_METRICS_CHARACTERS


def test_multi_window_history_badges_the_strongest_low_and_keeps_longer_lows() -> None:
    # Given - the price is a 6-month low but not an all-time low
    message = make_message(
        entry=EntryData(
            title="Item",
            link="https://example.test/item",
            description="",
            author="",
            timestamp=None,
            source_metrics=(SourceMetric("Price", "80 ден."),),
            price_change_percentage="-10.0%",
            price_direction=PriceDirection.DECREASE,
            price_history=(
                PriceHistoryWindow(30, "30-day", "80 ден.", "120 ден.", True),
                PriceHistoryWindow(90, "90-day", "75 ден.", "120 ден.", False),
                PriceHistoryWindow(180, "6-month", "80 ден.", "140 ден.", True),
                PriceHistoryWindow(None, "all-time", "70 ден.", "150 ден.", False),
            ),
        ),
    )

    # When
    metrics = get_metrics_content(message)

    # Then - only the strongest low is a badge; older lows remain visible
    assert "**6-month low**" in metrics
    assert "30-day low" not in metrics
    assert "90-day low" not in metrics
    assert "All-time low: 70 ден." in metrics


def test_multi_window_history_shows_range_and_longer_lows_when_not_a_low() -> None:
    # Given - a normal price move that is not a low in any window
    message = make_message(
        entry=EntryData(
            title="Item",
            link="https://example.test/item",
            description="",
            author="",
            timestamp=None,
            source_metrics=(SourceMetric("Price", "120 ден."),),
            price_change_percentage="-5.0%",
            price_direction=PriceDirection.DECREASE,
            price_history=(
                PriceHistoryWindow(30, "30-day", "100 ден.", "140 ден.", False),
                PriceHistoryWindow(180, "6-month", "80 ден.", "150 ден.", False),
                PriceHistoryWindow(None, "all-time", "70 ден.", "160 ден.", False),
            ),
        ),
    )

    # When
    metrics = get_metrics_content(message)

    # Then - the short range plus the older reference lows are all available
    assert "30-day range: 100 ден. – 140 ден." in metrics
    assert "6-month low: 80 ден." in metrics
    assert "All-time low: 70 ден." in metrics


def test_multi_window_history_all_time_low_uses_one_badge() -> None:
    # Given - the current price is the lowest ever recorded
    message = make_message(
        entry=EntryData(
            title="Item",
            link="https://example.test/item",
            description="",
            author="",
            timestamp=None,
            source_metrics=(SourceMetric("Price", "70 ден."),),
            price_change_percentage="-12.5%",
            price_direction=PriceDirection.DECREASE,
            price_history=(
                PriceHistoryWindow(30, "30-day", "70 ден.", "120 ден.", True),
                PriceHistoryWindow(180, "6-month", "70 ден.", "140 ден.", True),
                PriceHistoryWindow(None, "all-time", "70 ден.", "150 ден.", True),
            ),
        ),
    )

    # When
    metrics = get_metrics_content(message)

    # Then - the strongest possible badge is used and no low metric repeats it
    assert "**All-time low**" in metrics
    assert "6-month low:" not in metrics
    assert "All-time low:" not in metrics


def test_equal_price_restock_badges_without_redundant_previous_or_change() -> None:
    # Given - an item that came back at exactly the same price
    message = make_message(
        entry=EntryData(
            title="Item",
            link="https://example.test/item",
            description="",
            author="",
            timestamp=None,
            source_metrics=(
                SourceMetric("Price", "80 ден."),
                SourceMetric("Previous", "80 ден.", prior=True),
                SourceMetric("Stock", "In stock"),
                SourceMetric("Merchant", "Example"),
            ),
            restocked=True,
        ),
    )

    # When
    metrics = get_metrics_content(message)

    # Then - the restock is prominent and nothing repeats the same figure
    assert metrics == (
        f"Price: **80 ден.** · **Back in stock**\n{METRICS_GAP}\n-# Merchant: Example"
    )
    assert "Previous" not in metrics
    assert "Change" not in metrics
    assert "+0.0%" not in metrics
    assert "Stock" not in metrics


def test_restock_reports_outage_duration_and_prior_restocks() -> None:
    # Given - an item that returns after a long outage and has restocked before
    message = make_message(
        entry=EntryData(
            title="Item",
            link="https://example.test/item",
            description="",
            author="",
            timestamp=None,
            source_metrics=(
                SourceMetric("Price", "80 ден."),
                SourceMetric("Stock", "In stock"),
                SourceMetric("Merchant", "Example"),
            ),
            restocked=True,
            restock_outage_seconds=18 * 86_400,
            restock_count_90d=3,
        ),
    )

    # When
    metrics = get_metrics_content(message)

    # Then - the outage and repeat-restock history are supporting details
    assert "Out of stock: 18 days" in metrics
    assert "Prior restocks: 3 in 90 days" in metrics
    assert "Stock:" not in metrics


def test_restock_hides_a_brief_stock_flicker() -> None:
    # Given - an item that was unavailable for less than a day
    message = make_message(
        entry=EntryData(
            title="Item",
            link="https://example.test/item",
            description="",
            author="",
            timestamp=None,
            source_metrics=(SourceMetric("Price", "80 ден."),),
            restocked=True,
            restock_outage_seconds=3_600,
        ),
    )

    # Then - no outage line is worth the space
    assert "Out of stock" not in get_metrics_content(message)


@pytest.mark.parametrize(
    ("seconds", "expected"),
    [
        (18 * 86_400, "18 days"),
        (100 * 86_400, "3 months"),
        (800 * 86_400, "2 years"),
    ],
)
def test_restock_outage_duration_formatting(seconds: int, expected: str) -> None:
    message = make_message(
        entry=EntryData(
            title="Item",
            link="https://example.test/item",
            description="",
            author="",
            timestamp=None,
            source_metrics=(SourceMetric("Price", "80 ден."),),
            restocked=True,
            restock_outage_seconds=seconds,
        ),
    )

    assert f"Out of stock: {expected}" in get_metrics_content(message)


def test_restock_with_price_drop_keeps_previous_and_change() -> None:
    # Given - an item that restocked and dropped in price at the same time
    message = make_message(
        entry=EntryData(
            title="Item",
            link="https://example.test/item",
            description="",
            author="",
            timestamp=None,
            source_metrics=(
                SourceMetric("Price", "80 ден."),
                SourceMetric("Previous", "90 ден.", prior=True),
                SourceMetric("Stock", "7"),
            ),
            price_change_percentage="-11.1%",
            restocked=True,
        ),
    )

    # When
    metrics = get_metrics_content(message)

    # Then - the restock badge, previous price, and change all remain readable
    assert metrics == (
        "Price: **80 ден.** ~~90 ден.~~ · **Back in stock**\n"
        f"{METRICS_GAP}\n"
        "-# Change: -11.1%\n"
        "-# Stock: 7"
    )


def test_restock_with_period_low_shows_both_signals() -> None:
    # Given - a restock that is also the lowest price in the window
    message = make_message(
        entry=EntryData(
            title="Item",
            link="https://example.test/item",
            description="",
            author="",
            timestamp=None,
            source_metrics=(
                SourceMetric("Price", "80 ден."),
                SourceMetric("Previous", "90 ден.", prior=True),
            ),
            price_change_percentage="-11.1%",
            price_direction=PriceDirection.DECREASE,
            price_period_low="80 ден.",
            price_period_high="120 ден.",
            price_is_period_low=True,
            restocked=True,
        ),
    )

    # When
    metrics = get_metrics_content(message)

    # Then - both the restock and the period-low signals survive, neither
    # overwriting the other
    assert metrics == (
        "Price: **80 ден.** ~~90 ден.~~ · **Back in stock** · **30-day low**\n"
        f"{METRICS_GAP}\n"
        "-# Change: -11.1%"
    )


def test_restock_at_period_low_without_price_change_shows_both_badges() -> None:
    # Given - an item that came back at the same price, which is the window low
    message = make_message(
        entry=EntryData(
            title="Item",
            link="https://example.test/item",
            description="",
            author="",
            timestamp=None,
            source_metrics=(
                SourceMetric("Price", "80 ден."),
                SourceMetric("Previous", "80 ден.", prior=True),
                SourceMetric("Stock", "7"),
            ),
            restocked=True,
            price_period_low="80 ден.",
            price_period_high="120 ден.",
            price_is_period_low=True,
        ),
    )

    # When
    metrics = get_metrics_content(message)

    # Then - both signals are in the headline; no duplicate previous or change
    assert metrics == (
        "Price: **80 ден.** · **Back in stock** · **30-day low**\n"
        f"{METRICS_GAP}\n"
        "-# Stock: 7"
    )
    assert "Previous" not in metrics
    assert "Change" not in metrics
    assert "+0.0%" not in metrics
    assert "30-day range" not in metrics


def test_restock_not_at_period_low_shows_no_low_badge() -> None:
    # Given - a restock with a price drop that is not the period low
    message = make_message(
        entry=EntryData(
            title="Item",
            link="https://example.test/item",
            description="",
            author="",
            timestamp=None,
            source_metrics=(
                SourceMetric("Price", "85 ден."),
                SourceMetric("Previous", "90 ден.", prior=True),
                SourceMetric("Stock", "7"),
            ),
            restocked=True,
            price_change_percentage="-5.6%",
            price_direction=PriceDirection.DECREASE,
            price_period_low="80 ден.",
            price_period_high="120 ден.",
            price_is_period_low=False,
        ),
    )

    # When
    metrics = get_metrics_content(message)

    # Then - no low badge, but the range line adds useful context at the tail
    assert "Price: **85 ден.** ~~90 ден.~~ · **Back in stock**" in metrics
    assert "**30-day low**" not in metrics
    assert "-# Change: -5.6%" in metrics
    assert "-# 30-day range: 80 ден. – 120 ден." in metrics


def test_restock_without_history_fields_is_unchanged() -> None:
    # Given - a restock alert that carries no price-history context
    message = make_message(
        entry=EntryData(
            title="Item",
            link="https://example.test/item",
            description="",
            author="",
            timestamp=None,
            source_metrics=(
                SourceMetric("Price", "80 ден."),
                SourceMetric("Previous", "80 ден.", prior=True),
                SourceMetric("Stock", "7"),
            ),
            restocked=True,
        ),
    )

    # When
    metrics = get_metrics_content(message)

    # Then - the card renders exactly as before history fields were introduced
    assert metrics == (
        f"Price: **80 ден.** · **Back in stock**\n{METRICS_GAP}\n-# Stock: 7"
    )


def test_period_range_precedes_catalog_details() -> None:
    # Given - a dense price drop with a history range and catalog details
    message = make_message(
        entry=EntryData(
            title="Item",
            link="https://example.test/item",
            description="",
            author="",
            timestamp=None,
            source_metrics=(
                SourceMetric("Price", "11.450 ден."),
                SourceMetric("Previous", "12.450 ден.", prior=True),
                SourceMetric("Original", "13.990 ден."),
                SourceMetric("Product code", "KF560C36-32"),
                SourceMetric("Manufacturer", "Kingston"),
                SourceMetric("Stock", "7"),
            ),
            price_change_percentage="-8.0%",
            price_direction=PriceDirection.DECREASE,
            price_period_low="11.450 ден.",
            price_period_high="13.990 ден.",
            price_is_period_low=False,
        ),
    )

    # When
    metrics = get_metrics_content(message)

    # Then - the range is kept now that details share a line
    lines = metrics.splitlines()
    assert lines[0] == "Price: **11.450 ден.** ~~12.450 ден.~~"
    assert "Change: -8.0%" in metrics
    assert "30-day range: 11.450 ден. – 13.990 ден." in metrics
    assert "List price: 13.990 ден." in metrics
    assert "Product code: KF560C36-32" in metrics
    assert "Manufacturer: Kingston" in metrics
    assert "Stock: 7" in metrics
    assert "-# 30-day range: 11.450 ден. – 13.990 ден." in metrics
    # History is more decision-relevant than catalog trivia
    assert metrics.index("30-day range") < metrics.index("Stock: 7")
