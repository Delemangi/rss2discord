"""One price style across sources, and price lines that say each thing once."""

import pytest

from rss2discord.discord.card_metrics import build_metrics, metrics_with_price_details
from rss2discord.discord.price_text import is_placeholder_price, tidy_prices
from rss2discord.models import (
    EntryData,
    PriceDirection,
    PriceHistoryWindow,
    SourceMetric,
)


@pytest.mark.parametrize(
    ("raw", "tidy"),
    [
        ("7.403 ДЕН", "7.403 ден."),
        ("2,372.88 ден", "2.372,88 ден."),
        ("15,991 ден", "15.991 ден."),
        ("71.480,00 ден.", "71.480 ден."),
        ("141.890,00 MKD.", "141.890 ден."),
        ("12 500 МКД", "12.500 ден."),
        ("12500 МКД", "12.500 ден."),
        ("85 000 ЕУР", "85.000 €"),
        ("1,299.50 €", "1.299,50 €"),
        ("250 ЕУР / месечно", "250 € / month"),
        ("900 МКД /", "900 ден."),
        ("80 MKD – 1200 MKD", "80 ден. – 1.200 ден."),
        ("€4.49/mo", "€4.49/mo"),
        ("$0.50 / 1M", "$0.50 / 1M"),
        ("0.500 €", "0.500 €"),
        ("По Договор", "По Договор"),
    ],
)
def test_prices_share_one_style(raw: str, tidy: str) -> None:
    assert tidy_prices(raw) == tidy
    assert tidy_prices(tidy) == tidy


@pytest.mark.parametrize(
    ("price", "expected"),
    [("1 €", True), ("0 ден.", True), ("1.000 €", False), ("2 €", False)],
)
def test_placeholder_prices(price: str, *, expected: bool) -> None:
    assert is_placeholder_price(price) is expected


def _entry(
    *metrics: SourceMetric,
    change: str | None = None,
    discount: str | None = None,
    restocked: bool = False,
    history: tuple[PriceHistoryWindow, ...] = (),
) -> EntryData:
    return EntryData(
        title="Product",
        link="https://shop.example/product",
        description="",
        author="",
        timestamp=None,
        source_metrics=metrics,
        price_change_percentage=change,
        price_direction=PriceDirection.DECREASE if change else None,
        discount_percentage=discount,
        restocked=restocked,
        price_history=history,
    )


def _render(entry: EntryData) -> str:
    metrics, suffix = metrics_with_price_details(entry)
    return build_metrics(metrics, entry, headline_suffix=suffix) or ""


def test_listing_without_a_real_price_says_so() -> None:
    rendered = _render(_entry(SourceMetric("Price", "1 €")))

    assert rendered == "Price: **Not stated**"


def test_list_price_equal_to_the_previous_price_is_not_repeated() -> None:
    rendered = _render(
        _entry(
            SourceMetric("Price", "80 ден."),
            SourceMetric("Previous", "100 ден.", prior=True),
            SourceMetric("Original", "100 ден."),
            change="-20.0%",
            discount="20.0%",
        ),
    )

    assert "Price: **80 ден.** ~~100 ден.~~" in rendered
    assert "Change: -20.0%" in rendered
    assert "List price" not in rendered
    assert "off list" not in rendered


@pytest.mark.parametrize(("high", "badged"), [("80 ден.", False), ("95 ден.", True)])
def test_restock_low_needs_a_price_that_was_once_higher(
    high: str,
    *,
    badged: bool,
) -> None:
    rendered = _render(
        _entry(
            SourceMetric("Price", "80 ден."),
            restocked=True,
            history=(PriceHistoryWindow(None, "all-time", "80 ден.", high, True),),
        ),
    )

    assert ("All-time low" in rendered) is badged


def test_range_is_dropped_when_the_all_time_low_repeats_it() -> None:
    rendered = _render(
        _entry(
            SourceMetric("Price", "85 ден."),
            change="-5.0%",
            history=(
                PriceHistoryWindow(30, "30-day", "80 ден.", "95 ден.", False),
                PriceHistoryWindow(None, "all-time", "80 ден.", "99 ден.", False),
            ),
        ),
    )

    assert "All-time low: 80 ден." in rendered
    assert "range" not in rendered
