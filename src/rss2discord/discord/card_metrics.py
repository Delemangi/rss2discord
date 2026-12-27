"""Price and source metric lines for entry cards."""

import re
from typing import Final

from rss2discord.defaults import RESTOCK_HISTORY_WINDOW_DAYS
from rss2discord.discord.card_spec import (
    MAX_METRICS_CHARACTERS,
    MAX_RENDERED_METRICS,
    METRICS_GAP,
    SUBTEXT_PREFIX,
)
from rss2discord.discord.card_text import (
    bounded_join,
    escape_metadata_text,
    format_day,
    truncate_rendered_text,
)
from rss2discord.discord.price_text import (
    UNSTATED_PRICE,
    is_placeholder_price,
    tidy_prices,
)
from rss2discord.models import (
    EntryData,
    PriceDirection,
    PriceHistoryWindow,
    SourceMetric,
)

MAX_METRIC_LABEL_CHARACTERS: Final = 48
MAX_METRIC_VALUE_CHARACTERS: Final = 64
# Brief stock flickers are not worth a card line; only a real outage is.
MIN_RESTOCK_OUTAGE_SECONDS: Final = 86_400
HEADLINE_BADGE_SEPARATOR: Final = " · "
# Dates a reader wants to see as "in 12 days"; a deadline runs until its day ends.
DEADLINE_LABELS: Final = frozenset({"Apply by", "Due", "Deprecating"})
PAST_DATE_LABELS: Final = frozenset({"Added", "Released"})
TIMESTAMP_TOKEN: Final[re.Pattern[str]] = re.compile(r"<t:\d+:[RrFfTtDd]>")


def _format_discount_percentage(percentage: str) -> str:
    """Return a compact discount badge from a percentage string.

    Whole percentages drop the fractional part; others keep up to one decimal
    place. This matches how people read discounts: ``20% off`` reads more
    naturally than ``20.0% off``, while ``24.6% off`` keeps its precision.
    """
    text = percentage.strip()
    if not text.endswith("%"):
        return f"{text} off list"
    value_text = text[:-1].strip()
    if "." in value_text:
        value_text = value_text.rstrip("0").rstrip(".")
    return f"{value_text or '0'}% off list"


def metrics_with_price_details(
    entry: EntryData,
) -> tuple[tuple[SourceMetric, ...], str | None]:
    """Insert derived change, discount, and price-history context into metrics.

    Returns the adjusted metrics plus an optional badge to append to the
    headline metric. Discovery cards badge the headline so the saving is
    the first thing a reader sees; price-change cards keep the discount as a
    supporting metric so the headline does not carry two unlabelled
    percentages (``20% off`` versus ``Change: -10.0%``). A genuine period
    low is promoted to the headline for price drops and restocks; otherwise
    the period range is appended as compact context when there is room.
    """
    metrics = list(entry.source_metrics)
    headline_badges: list[str] = []

    if entry.restocked:
        _remove_restock_noise(entry, metrics)
        headline_badges.append("**Back in stock**")

    _insert_change_metric(entry, metrics)
    _promote_discovery_reference_price(entry, metrics)
    _insert_discount_metric(entry, metrics, headline_badges)
    _apply_period_history(entry, metrics, headline_badges)
    if entry.restocked:
        _append_restock_history(entry, metrics)
    _drop_repeated_list_price(metrics)
    _name_placeholder_price(entry, metrics)

    headline_badge = (
        HEADLINE_BADGE_SEPARATOR.join(headline_badges) if headline_badges else None
    )
    return tuple(_disambiguate_reference_price(metrics)), headline_badge


def _drop_repeated_list_price(metrics: list[SourceMetric]) -> None:
    """Drop a list price equal to the struck-through one, and its discount.

    The previous price and the change already say both.
    """
    prior = next((metric for metric in metrics[1:] if metric.prior), None)
    if prior is None or not any(
        metric.label == "Original" and not metric.prior and metric.value == prior.value
        for metric in metrics
    ):
        return
    metrics[:] = [
        metric
        for metric in metrics
        if metric.prior or metric.label not in {"Original", "Discount"}
    ]


def _name_placeholder_price(entry: EntryData, metrics: list[SourceMetric]) -> None:
    """Say that a listing states no price instead of showing "1 €"."""
    if (
        metrics
        and entry.price_change_percentage is None
        and metrics[0].label == "Price"
        and is_placeholder_price(metrics[0].value)
    ):
        metrics[0] = SourceMetric("Price", UNSTATED_PRICE)


def _disambiguate_reference_price(
    metrics: list[SourceMetric],
) -> list[SourceMetric]:
    """Name the list price once a struck-through previous price is also shown.

    Current price, previous price, and ``Original`` on one card are three
    different numbers with two indistinguishable labels. ``Original`` is the
    catalogue's own reference price, so call it that when the comparison price
    already occupies the headline.
    """
    has_visible_prior = any(metric.prior for metric in metrics[1:MAX_RENDERED_METRICS])
    if not has_visible_prior or not any(
        metric.label == "Original" for metric in metrics
    ):
        return metrics
    return [
        SourceMetric("List price", metric.value, metric.prior)
        if metric.label == "Original"
        else metric
        for metric in metrics
    ]


def _remove_restock_noise(entry: EntryData, metrics: list[SourceMetric]) -> None:
    """Drop details a restock card would otherwise repeat."""
    _drop_duplicate_previous_price(entry, metrics)
    metrics[:] = [
        metric
        for metric in metrics
        if not (
            metric.label == "Stock" and metric.value.strip().casefold() == "in stock"
        )
    ]


def _append_restock_history(entry: EntryData, metrics: list[SourceMetric]) -> None:
    """Add how long the item was unavailable and how often it restocked."""
    if entry.restock_outage_seconds is not None and (
        entry.restock_outage_seconds >= MIN_RESTOCK_OUTAGE_SECONDS
    ):
        metrics.append(
            SourceMetric(
                "Out of stock",
                _format_outage_duration(entry.restock_outage_seconds),
            ),
        )
    if entry.restock_count_90d:
        metrics.append(
            SourceMetric(
                "Prior restocks",
                f"{entry.restock_count_90d} in {RESTOCK_HISTORY_WINDOW_DAYS} days",
            ),
        )


def _format_outage_duration(seconds: int) -> str:
    days = max(0, seconds) // 86_400
    if days < 1:
        return "less than a day"
    if days == 1:
        return "1 day"
    if days < 60:
        return f"{days} days"
    if days < 365:
        months = days // 30
        return f"{months} month" if months == 1 else f"{months} months"
    years = days // 365
    return f"{years} year" if years == 1 else f"{years} years"


def _drop_duplicate_previous_price(
    entry: EntryData,
    metrics: list[SourceMetric],
) -> None:
    """Drop a previous price equal to the current one on an equal-price restock."""
    if entry.price_change_percentage is not None:
        return
    previous_index = next(
        (index for index, item in enumerate(metrics) if item.label == "Previous"),
        None,
    )
    if previous_index is None:
        return
    price_index = next(
        (index for index, item in enumerate(metrics) if item.label == "Price"),
        None,
    )
    if price_index is None:
        return
    if metrics[price_index].value != metrics[previous_index].value:
        return
    metrics.pop(previous_index)


def _insert_change_metric(entry: EntryData, metrics: list[SourceMetric]) -> None:
    percentage = entry.price_change_percentage
    if (
        percentage is None
        or percentage in {"+0.0%", "-0.0%"}
        or any(metric.label == "Change" for metric in metrics)
    ):
        return
    prior_index = next(
        (index for index, item in enumerate(metrics) if item.prior),
        None,
    )
    metrics.insert(
        prior_index + 1 if prior_index is not None else 1,
        SourceMetric("Change", percentage),
    )


def _promote_discovery_reference_price(
    entry: EntryData,
    metrics: list[SourceMetric],
) -> None:
    """Show the list price beside the current price on discounted discoveries."""
    if (
        entry.price_change_percentage is not None
        or entry.discount_percentage is None
        or entry.restocked
    ):
        return
    original_index = next(
        (
            index
            for index, metric in enumerate(metrics)
            if metric.label in {"Original", "List price"} and not metric.prior
        ),
        None,
    )
    if original_index is None:
        return
    if any(metric.prior for metric in metrics[1:]):
        return
    original = metrics.pop(original_index)
    metrics.insert(1, SourceMetric(original.label, original.value, prior=True))


def _insert_discount_metric(
    entry: EntryData,
    metrics: list[SourceMetric],
    headline_badges: list[str],
) -> None:
    discount = entry.discount_percentage
    if discount is None or any(metric.label == "Discount" for metric in metrics):
        return
    formatted = _format_discount_percentage(discount)
    if entry.price_change_percentage is None:
        # Discovery card: badge the headline instead of burying it in details.
        headline_badges.append(f"**{formatted}**")
        return
    # Price-change card: keep discount readable in the supporting line.
    original_index = next(
        (index for index, item in enumerate(metrics) if item.label == "Original"),
        None,
    )
    if original_index is not None:
        insert_at = original_index + 1
    else:
        price_index = next(
            (index for index, item in enumerate(metrics) if item.label == "Price"),
            None,
        )
        insert_at = price_index + 1 if price_index is not None else len(metrics)
    metrics.insert(insert_at, SourceMetric("Discount", formatted))


def _entry_price_windows(entry: EntryData) -> tuple[PriceHistoryWindow, ...]:
    """Return multi-window history, falling back to the legacy 30-day fields."""
    if entry.price_history:
        return entry.price_history
    if entry.price_period_low is None or entry.price_period_high is None:
        return ()
    return (
        PriceHistoryWindow(
            days=entry.price_period_days,
            label=f"{entry.price_period_days}-day",
            low=entry.price_period_low,
            high=entry.price_period_high,
            is_low=entry.price_is_period_low,
        ),
    )


def _apply_period_history(
    entry: EntryData,
    metrics: list[SourceMetric],
    headline_badges: list[str],
) -> None:
    windows = _entry_price_windows(entry)
    if not windows:
        return
    if not entry.restocked and entry.price_change_percentage is None:
        return
    low_index = next(
        (
            index
            for index in range(len(windows) - 1, -1, -1)
            # A price that never moved is not a low.
            if windows[index].is_low and windows[index].low != windows[index].high
        ),
        None,
    )
    if low_index is not None:
        if not entry.restocked and not _is_price_decrease(entry):
            return
        _append_period_low_badge(windows[low_index], headline_badges)
        badge_low = windows[low_index].low
        for window in _distinct_low_windows(windows[low_index + 1 :], badge_low):
            _append_period_low_metric(window, metrics)
        _append_last_cheap_metric(entry, metrics)
        return
    longer_lows = _distinct_low_windows(windows[1:], None)
    # A longer window's low says more than a range that starts at the same price.
    if all(window.low != windows[0].low for window in longer_lows):
        _append_period_range_metric(windows[0], metrics)
    for window in longer_lows:
        _append_period_low_metric(window, metrics)
    _append_last_cheap_metric(entry, metrics)


def _period_label(window: PriceHistoryWindow) -> str:
    return window.label.capitalize()


def _distinct_low_windows(
    windows: tuple[PriceHistoryWindow, ...],
    skip_value: str | None,
) -> tuple[PriceHistoryWindow, ...]:
    """Keep one reference low per value, preferring the longest window."""
    by_value: dict[str, PriceHistoryWindow] = {}
    for window in windows:
        if window.is_low or window.low == skip_value:
            continue
        by_value[window.low] = window
    return tuple(by_value.values())


def _append_period_low_badge(
    window: PriceHistoryWindow,
    headline_badges: list[str],
) -> None:
    """Add the strongest price-history low badge once."""
    badge = f"**{_period_label(window)} low**"
    if badge not in headline_badges:
        headline_badges.append(badge)


def _append_period_low_metric(
    window: PriceHistoryWindow,
    metrics: list[SourceMetric],
) -> None:
    """Append a longer-window low so the current price can be compared to it."""
    label = f"{_period_label(window)} low"
    if any(metric.label == label for metric in metrics):
        return
    value = window.low
    if window.days is None and window.low_observed_at is not None and not window.is_low:
        value = f"{window.low} · <t:{window.low_observed_at}:R>"
    metrics.append(SourceMetric(label, value))


def _append_last_cheap_metric(
    entry: EntryData,
    metrics: list[SourceMetric],
) -> None:
    """Show when the current price was last matched or beaten."""
    if entry.price_last_cheap_at is None:
        return
    label = "Last this cheap"
    if not any(metric.label == label for metric in metrics):
        metrics.append(
            SourceMetric(label, f"<t:{entry.price_last_cheap_at}:R>"),
        )


def _append_period_range_metric(
    window: PriceHistoryWindow,
    metrics: list[SourceMetric],
) -> None:
    """Append a compact price-history range when the values are usable.

    The range is added at the tail so it is the first thing the render cap
    drops when metrics are crowded, leaving price, change, and restock badges
    intact.
    """
    label = f"{window.label} range"
    if window.low != window.high and not any(
        metric.label == label for metric in metrics
    ):
        metrics.append(SourceMetric(label, f"{window.low} – {window.high}"))


def _is_price_decrease(entry: EntryData) -> bool:
    """Return whether the price move is a decrease, if known."""
    if entry.price_direction is not None:
        return entry.price_direction == PriceDirection.DECREASE
    percentage = entry.price_change_percentage
    if percentage is None:
        return False
    return percentage.lstrip().startswith("-")


def build_metrics(
    metrics: tuple[SourceMetric, ...],
    entry: EntryData,
    headline_suffix: str | None = None,
) -> str | None:
    if not metrics:
        return None
    rendered = metrics[:MAX_RENDERED_METRICS]
    prior_index = next(
        (index for index, metric in enumerate(rendered) if index > 0 and metric.prior),
        None,
    )
    prior = rendered[prior_index] if prior_index is not None else None
    headline = _render_headline_metric(rendered[0], prior)
    if headline_suffix:
        if headline:
            headline = f"{headline}{HEADLINE_BADGE_SEPARATOR}{headline_suffix}"
        else:
            headline = headline_suffix
    supporting = _grouped_supporting_metrics(rendered, prior_index, entry)

    # Group related details rather than spending one line on every field. A
    # dense product alert would otherwise turn into a wall of subtext lines.
    # Reserved up front so the gap can never be the reason a group is dropped.
    gap_cost = len("\n") + len(METRICS_GAP) if headline else 0
    remaining = MAX_METRICS_CHARACTERS - len(headline) - gap_cost
    supporting_lines = _supporting_metric_lines(supporting, remaining, bool(headline))

    lines = [headline] if headline else []
    # Only worth its characters when it actually separates something.
    if headline and supporting_lines:
        lines.append(METRICS_GAP)
    lines.extend(supporting_lines)
    if not lines:
        return None
    return "\n".join(lines)


def _is_low_value_metric(entry: EntryData, metric: SourceMetric) -> bool:
    """Drop fields that rarely help a reader decide anything."""
    label = metric.label.strip().casefold()
    value = metric.value.strip().casefold()
    if label in {"views", "expires"}:
        return True
    if label == "type" and value in {"story", "link"}:
        return True
    if label == "online" and value in {"available", "online", "yes"}:
        return True
    if label == "stock" and value in {"in stock", "available"}:
        return True
    if label == "domain" and value.endswith((".redd.it", ".twimg.com")):
        return True
    if label in {"manufacturer", "code", "sku", "product code", "merchant", "category"}:
        title = entry.title.strip().casefold()
        return len(value) >= 4 and value in title
    return False


def _grouped_supporting_metrics(
    metrics: tuple[SourceMetric, ...],
    prior_index: int | None,
    entry: EntryData,
) -> tuple[tuple[SourceMetric, ...], ...]:
    """Group supporting metrics into movement, history, and detail lines."""
    deduped: list[SourceMetric] = []
    seen: set[tuple[str, str]] = {(metrics[0].label, metrics[0].value)}
    if prior_index is not None:
        seen.add((metrics[prior_index].label, metrics[prior_index].value))
    for index, metric in enumerate(metrics):
        if index in (0, prior_index) or _is_low_value_metric(entry, metric):
            continue
        key = (metric.label, metric.value)
        if key in seen:
            continue
        seen.add(key)
        deduped.append(metric)

    movement: list[SourceMetric] = []
    history: list[SourceMetric] = []
    details: list[SourceMetric] = []
    for metric in deduped:
        if metric.label in {"Change", "Discount"}:
            movement.append(metric)
        elif metric.label == "Last this cheap" or metric.label.endswith(
            (" low", " range"),
        ):
            history.append(metric)
        else:
            details.append(metric)
    return tuple(
        group for group in (tuple(movement), tuple(history), tuple(details)) if group
    )


def _supporting_metric_lines(
    groups: tuple[tuple[SourceMetric, ...], ...],
    remaining: int,
    has_headline: bool,
) -> list[str]:
    supporting_lines: list[str] = []
    for group in groups:
        rendered = [_render_metric(metric) for metric in group]
        rendered = [line for line in rendered if line]
        if not rendered:
            continue
        newline_cost = len("\n") if supporting_lines or has_headline else 0
        line_budget = remaining - len(SUBTEXT_PREFIX) - newline_cost
        line = bounded_join(rendered, line_budget, separator=HEADLINE_BADGE_SEPARATOR)
        if line is None:
            continue
        text = f"{SUBTEXT_PREFIX}{line}"
        remaining -= len(text) + newline_cost
        supporting_lines.append(text)
    return supporting_lines


def _render_headline_metric(metric: SourceMetric, prior: SourceMetric | None) -> str:
    label, value = _metric_parts(metric)
    if not value:
        rendered = label
    elif not label:
        rendered = f"**{value}**"
    else:
        rendered = f"{label}: **{value}**"
    if prior is None:
        return rendered
    # The strike-through says "was" on its own, so the prior metric's own label
    # would only repeat what the styling already communicates.
    _, prior_value = _metric_parts(prior)
    if not prior_value:
        return rendered
    return f"{rendered} ~~{prior_value}~~"


def _render_metric(metric: SourceMetric) -> str:
    label, value = _metric_parts(metric)
    if not label:
        return value
    if not value:
        return label
    return f"{label}: {value}"


def _metric_parts(metric: SourceMetric) -> tuple[str, str]:
    # Clip before escaping so a clipped value can never split an escape pair,
    # which would leak a stray backslash into the rendered card.
    label = escape_metadata_text(
        truncate_rendered_text(metric.label, MAX_METRIC_LABEL_CHARACTERS),
    )
    value = _escape_metric_value(
        truncate_rendered_text(_readable_value(metric), MAX_METRIC_VALUE_CHARACTERS),
    )
    return label, value


def _readable_value(metric: SourceMetric) -> str:
    if metric.label in DEADLINE_LABELS | PAST_DATE_LABELS:
        day = format_day(metric.value, end_of_day=metric.label in DEADLINE_LABELS)
        if day is not None:
            return day
    return tidy_prices(metric.value)


def _escape_metric_value(text: str) -> str:
    """Escape metric text while preserving Discord relative timestamps."""
    parts: list[str] = []
    start = 0
    for match in TIMESTAMP_TOKEN.finditer(text):
        parts.append(escape_metadata_text(text[start : match.start()]))
        parts.append(match.group(0))
        start = match.end()
    parts.append(escape_metadata_text(text[start:]))
    return "".join(parts)
