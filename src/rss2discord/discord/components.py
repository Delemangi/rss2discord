import re
from collections.abc import Callable, Sequence
from datetime import UTC, datetime
from typing import Final
from urllib.parse import quote

from rss2discord.configuration import FeedConfig
from rss2discord.defaults import RESTOCK_HISTORY_WINDOW_DAYS
from rss2discord.discord.pwn_watch import (
    is_pwn_watch_feed,
    present_pwn_watch,
    severity_color,
)
from rss2discord.discord.source_labels import source_label
from rss2discord.models import (
    EntryData,
    PriceDirection,
    PriceHistoryWindow,
    SourceMetric,
)
from rss2discord.url_normalization import (
    MAX_HTTP_URL_LENGTH,
    normalize_http_url,
    normalize_remote_media_url,
)

type JSONValue = (
    bool | int | float | str | list[JSONValue] | dict[str, JSONValue] | None
)

DEFAULT_ACCENT_COLOR: Final = 5814783
# A price move states its own direction through the accent bar, so the reader
# can tell a drop from a rise before parsing any numbers. Read from the buyer's
# side: cheaper is good news.
PRICE_DECREASE_ACCENT_COLOR: Final = 0x3BA55D
PRICE_INCREASE_ACCENT_COLOR: Final = 0xED4245
IS_COMPONENTS_V2: Final = 1 << 15
TEXT_DISPLAY_COMPONENT: Final = 10
SECTION_COMPONENT: Final = 9
THUMBNAIL_COMPONENT: Final = 11
MEDIA_GALLERY_COMPONENT: Final = 12
SEPARATOR_COMPONENT: Final = 14
CONTAINER_COMPONENT: Final = 17
ACTION_ROW_COMPONENT: Final = 1
BUTTON_COMPONENT: Final = 2
LINK_BUTTON_STYLE: Final = 5
MAX_BUTTON_URL_CHARACTERS: Final = 512
MAX_BUTTON_LABEL_CHARACTERS: Final = 80
DISCUSSION_LABEL: Final = "Discussion"
DISCUSSION_EMOJI: Final = "\N{SPEECH BALLOON}"
NON_ALPHANUMERIC: Final[re.Pattern[str]] = re.compile(r"[\W_]+")

# Discord counts every Text Display in the message against one shared budget.
MAX_TEXT_DISPLAY_CHARACTERS: Final = 4000
MAX_THUMBNAIL_DESCRIPTION_CHARACTERS: Final = 1024
# A shorter title, such as "v1" or "Sale", may open a description by chance.
MIN_REPEATED_TITLE_CHARACTERS: Final = 12

# Per-block ceilings. They sum to well under the shared budget so the
# description always keeps a usable share no matter how hostile an entry is.
MAX_HEADING_CHARACTERS: Final = 1024
MAX_HEADING_TITLE_CHARACTERS: Final = 300
MAX_METRICS_CHARACTERS: Final = 512
MAX_FOOTER_LINE_CHARACTERS: Final = 512
MAX_METRIC_LABEL_CHARACTERS: Final = 48
MAX_METRIC_VALUE_CHARACTERS: Final = 64
# Keep free-text bodies scannable; the linked source carries the full text.
MAX_DESCRIPTION_CHARACTERS: Final = 600
# A hard input bound protects the renderer. Grouping keeps the visible output
# to a few lines, so this sits above the densest producer metrics while still
# stopping hostile or malformed lists.
MAX_RENDERED_METRICS: Final = 16
MAX_MEDIA_GALLERY_ITEMS: Final = 10
# A well-formed <t:...:R> is tiny; this only bounds unparseable timestamps,
# which fall back to being echoed verbatim.
MAX_FOOTER_TIMESTAMP_CHARACTERS: Final = 128
# Brief stock flickers are not worth a card line; only a real outage is.
MIN_RESTOCK_OUTAGE_SECONDS: Final = 86_400

SEPARATOR_SPACING_COMPACT: Final = 1
METADATA_SEPARATOR: Final = " • "
HEADLINE_BADGE_SEPARATOR: Final = " · "
SUBTEXT_PREFIX: Final = "-# "
# Always written as an escape, so the character stays visible to whoever edits
# this. It splits a bare link's scheme to stop Discord auto-linking it, and it
# fills the blank line below.
ZERO_WIDTH_SPACE: Final = "\u200b"
# A Separator component cannot sit inside a Section, and its smallest spacing is
# several lines tall regardless, so the gap above the supporting metrics is a
# blank subtext line instead: subtext line height keeps it to roughly one line.
METRICS_GAP: Final = f"{SUBTEXT_PREFIX}{ZERO_WIDTH_SPACE}"
ELLIPSIS: Final = "…"
UNTITLED_ENTRY: Final = "No Title"
ATTACHMENT_FILENAMES: Final = frozenset(
    {
        "product-image.gif",
        "product-image.jpg",
        "product-image.png",
        "product-image.webp",
    },
)
BARE_LINK_PREFIX: Final[re.Pattern[str]] = re.compile(
    r"\b(?:https?://|www\.)",
    re.IGNORECASE,
)
LINE_BREAK: Final[re.Pattern[str]] = re.compile("[\r\n\v\f\u2028\u2029]+")
TIMESTAMP_TOKEN: Final[re.Pattern[str]] = re.compile(r"<t:\d+:[RrFfTtDd]>")


def build_components_v2_payload(
    feed: FeedConfig,
    entry: EntryData,
    source_title: str,
    *,
    attachment_filename: str | None = None,
    include_source_identity: bool = True,
) -> dict[str, JSONValue]:
    """Render an entry as a Components V2 container.

    The card is ordered by what a reader needs first: title, then the entry's
    metrics, then its description, and only then the provenance footer. The
    first entry in ``source_metrics`` is treated as the headline metric and is
    rendered at body size; every transport already orders its metrics that way.
    """
    link = _safe_markdown_url(entry.link)
    pwn_watch = is_pwn_watch_feed(feed.strategy, feed.url)
    presentation = (
        present_pwn_watch(entry.title, entry.description) if pwn_watch else None
    )
    title = entry.title
    if presentation is not None:
        title = presentation.title
    elif entry.price_direction is PriceDirection.DECREASE:
        title = f"Price drop: {entry.title}"
    elif entry.price_direction is PriceDirection.INCREASE:
        title = f"Price rise: {entry.title}"
    heading = _build_heading(title, link)
    severity = presentation.severity if presentation is not None else None
    badge = f"**{severity.upper()} SEVERITY**" if severity else None
    metrics_with_details, headline_discount_badge = _metrics_with_price_details(entry)
    metrics = _build_metrics(
        metrics_with_details,
        entry,
        headline_suffix=headline_discount_badge,
    )
    footer = (
        _build_pwn_watch_footer(entry, severity, link)
        if pwn_watch
        else _build_footer(
            entry,
            feed,
            source_title,
            link,
            include_source_identity=include_source_identity,
        )
    )
    description = _truncate_description(
        presentation.description
        if presentation is not None
        else _without_leading_title(entry.description, entry.title),
        max(
            0,
            _description_budget(heading, metrics, footer)
            - (len(badge) if badge else 0),
        ),
    )

    safe_image_url, gallery_component = _resolve_image_presentation(
        entry,
        attachment_filename,
    )

    container_components: list[JSONValue] = []
    heading_component = _text_display(heading)
    metrics_component = _text_display(metrics) if metrics is not None else None
    description_component = _text_display(description) if description else None
    badge_component = _text_display(badge) if badge else None

    container_components = _layout_content(
        safe_image_url,
        entry.title,
        heading_component,
        metrics_component,
        description_component,
        badge_component=badge_component,
    )
    if gallery_component is not None:
        container_components.append(gallery_component)

    if footer:
        container_components.append(
            {
                "divider": True,
                "spacing": SEPARATOR_SPACING_COMPACT,
                "type": SEPARATOR_COMPONENT,
            },
        )
        container_components.append(_text_display(footer))
    buttons = None if pwn_watch else _link_buttons(entry, link)
    if buttons is not None:
        container_components.append(buttons)

    payload: dict[str, JSONValue] = {
        "allowed_mentions": {"parse": []},
        "components": [
            {
                "accent_color": severity_color(severity) or _accent_color(feed, entry),
                "components": container_components,
                "type": CONTAINER_COMPONENT,
            },
        ],
        "flags": IS_COMPONENTS_V2,
    }
    if feed.webhook_name:
        payload["username"] = feed.webhook_name
    if feed.webhook_avatar:
        payload["avatar_url"] = feed.webhook_avatar
    return payload


def _layout_content(
    safe_image_url: str | None,
    title: str,
    heading_component: JSONValue,
    metrics_component: JSONValue,
    description_component: JSONValue,
    *,
    badge_component: JSONValue,
) -> list[JSONValue]:
    container_components: list[JSONValue] = []
    if safe_image_url is not None:
        # A Section pairs its children with the thumbnail. Keep it to the title
        # and the metrics so a long description gets the full container width.
        section_children, trailing = _section_content(
            heading_component,
            metrics_component,
            description_component,
        )
        container_components.append(
            {
                "accessory": {
                    "description": _thumbnail_description(title),
                    "media": {"url": safe_image_url},
                    "type": THUMBNAIL_COMPONENT,
                },
                "components": section_children,
                "type": SECTION_COMPONENT,
            },
        )
        if badge_component is not None:
            container_components.insert(0, badge_component)
        container_components.extend(trailing)
    else:
        if badge_component is not None:
            container_components.append(badge_component)
        container_components.append(heading_component)
        if metrics_component is not None:
            container_components.append(metrics_component)
        if description_component is not None:
            container_components.append(description_component)

    return container_components


def _section_content(
    heading: JSONValue,
    metrics: JSONValue,
    description: JSONValue,
) -> tuple[list[JSONValue], list[JSONValue]]:
    children: list[JSONValue] = [heading]
    trailing: list[JSONValue] = []
    if metrics is not None:
        children.append(metrics)
        if description is not None:
            trailing.append(description)
    elif description is not None:
        children.append(description)
    return children, trailing


def _text_display(content: str) -> dict[str, JSONValue]:
    return {"content": content, "type": TEXT_DISPLAY_COMPONENT}


def _accent_color(feed: FeedConfig, entry: EntryData) -> int:
    """Direction wins over the feed's colour: which way the price moved is the
    whole point of the alert, and matters more than per-feed branding."""
    match entry.price_direction:
        case PriceDirection.DECREASE:
            return PRICE_DECREASE_ACCENT_COLOR
        case PriceDirection.INCREASE:
            return PRICE_INCREASE_ACCENT_COLOR
    if entry.accent_color is not None:
        return entry.accent_color
    if feed.embed_color is not None:
        return feed.embed_color
    return DEFAULT_ACCENT_COLOR


def _resolve_image_presentation(
    entry: EntryData,
    attachment_filename: str | None,
) -> tuple[str | None, dict[str, JSONValue] | None]:
    """Return either a thumbnail URL or a media gallery component, never both.

    Report attachments keep their existing attachment/thumbnail behaviour.
    When an entry carries a gallery, the gallery replaces the thumbnail.
    If the gallery has no safe URLs, fall back to the single ``image_url``.
    """
    if attachment_filename is not None:
        if attachment_filename in ATTACHMENT_FILENAMES:
            return f"attachment://{attachment_filename}", None
        return None, None
    gallery = _build_media_gallery(entry.image_urls, entry.title)
    if gallery is not None:
        return None, gallery
    return _resolve_image_url(entry), None


def _resolve_image_url(entry: EntryData) -> str | None:
    return _safe_remote_media_url(entry.image_url) if entry.image_url else None


def _build_media_gallery(
    image_urls: tuple[str, ...],
    title: str,
) -> dict[str, JSONValue] | None:
    """Build a Discord Media Gallery component from up to ten safe URLs."""
    if not image_urls:
        return None
    description = _thumbnail_description(title)
    seen: set[str] = set()
    items: list[JSONValue] = []
    for url in image_urls:
        if len(items) >= MAX_MEDIA_GALLERY_ITEMS:
            break
        safe_url = _safe_remote_media_url(url)
        if safe_url is None or safe_url in seen:
            continue
        seen.add(safe_url)
        items.append(
            {
                "description": description,
                "media": {"url": safe_url},
            },
        )
    if not items:
        return None
    return {"items": items, "type": MEDIA_GALLERY_COMPONENT}


def _without_leading_title(description: str, title: str) -> str:
    """Drop a copy of the title that opens the description.

    Classified ads often start their text with the ad's own title, sometimes
    behind an emoji, which the card's heading already shows.
    """
    title_words = [_comparable_word(word) for word in title.split()]
    if len(" ".join(title_words)) < MIN_REPEATED_TITLE_CHARACTERS:
        return description
    tokens = list(re.finditer(r"\S+", description))
    start = 0
    while start < len(tokens) and not any(
        character.isalnum() for character in tokens[start].group(0)
    ):
        start += 1
    candidate = tokens[start : start + len(title_words)]
    if (
        len(candidate) < len(title_words)
        or [_comparable_word(token.group(0)) for token in candidate] != title_words
    ):
        return description
    rest = description[candidate[-1].end() :]
    return rest.lstrip(" \t\n\r-–—:·|•").lstrip()


def _comparable_word(word: str) -> str:
    return word.casefold().strip(".,;:!?\"'“”„«»()[]")


def _description_budget(heading: str, metrics: str | None, footer: str) -> int:
    used = len(heading) + len(footer)
    if metrics is not None:
        used += len(metrics)
    return min(
        MAX_DESCRIPTION_CHARACTERS,
        max(0, MAX_TEXT_DISPLAY_CHARACTERS - used),
    )


def _build_heading(title: str, safe_link: str | None) -> str:
    # A heading occupies a single line, so a break in the title would let feed
    # text close it and forge further lines - including a counterfeit of the
    # grey provenance footer - inside the container.
    # Runs of spaces, such as Neptun's leading space after "Price drop: ",
    # collapse to one.
    title = " ".join(LINE_BREAK.sub(" ", title).split()) or UNTITLED_ENTRY
    # Bound the visible title on its own. A URL costs budget but no width, so
    # measuring the whole linked construct would strip the link off entries
    # whose address merely carries a long query string.
    # Discord's exact Markdown parser/escape behavior is not specified by the
    # API docs. The upstream simple-markdown source supports balanced nested
    # label brackets, but is not proof of Discord's deployed parser. Use literal
    # brackets only for a narrow, balanced label without escapes or nested-link
    # syntax; retain the conservative old escaping for everything else.
    literal_label = safe_link is not None and _is_safe_literal_link_label(title)
    escape = (lambda value: value) if literal_label else _escape_markdown_link_text
    escaped = escape(title)
    if len(escaped) > MAX_HEADING_TITLE_CHARACTERS:
        escaped = _truncate_escaped_text(
            title,
            MAX_HEADING_TITLE_CHARACTERS,
            escape,
        )
    if literal_label and not _is_safe_literal_link_label(
        escaped.removesuffix(ELLIPSIS),
    ):
        escaped = _truncate_escaped_text(
            title,
            MAX_HEADING_TITLE_CHARACTERS,
            _escape_markdown_link_text,
        )
    if safe_link is not None:
        # Link only when the whole construct fits: truncating a Markdown link
        # would leave a mangled URL or broken syntax behind.
        linked = f"## [{escaped}]({safe_link})"
        if len(linked) <= MAX_HEADING_CHARACTERS:
            return linked
    return f"## {escaped}"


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


def _metrics_with_price_details(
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

    headline_badge = (
        HEADLINE_BADGE_SEPARATOR.join(headline_badges) if headline_badges else None
    )
    return tuple(_disambiguate_reference_price(metrics)), headline_badge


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
    if percentage is None or any(metric.label == "Change" for metric in metrics):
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
        (index for index in range(len(windows) - 1, -1, -1) if windows[index].is_low),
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
    _append_period_range_metric(windows[0], metrics)
    for window in _distinct_low_windows(windows[1:], None):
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


def _build_metrics(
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
        line = _bounded_join(rendered, line_budget, separator=HEADLINE_BADGE_SEPARATOR)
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
    label = _escape_metadata_text(
        _truncate_rendered_text(metric.label, MAX_METRIC_LABEL_CHARACTERS),
    )
    value = _escape_metric_value(
        _truncate_rendered_text(metric.value, MAX_METRIC_VALUE_CHARACTERS),
    )
    return label, value


def _escape_metric_value(text: str) -> str:
    """Escape metric text while preserving Discord relative timestamps."""
    parts: list[str] = []
    start = 0
    for match in TIMESTAMP_TOKEN.finditer(text):
        parts.append(_escape_metadata_text(text[start : match.start()]))
        parts.append(match.group(0))
        start = match.end()
    parts.append(_escape_metadata_text(text[start:]))
    return "".join(parts)


def _build_footer(
    entry: EntryData,
    feed: FeedConfig,
    source_title: str,
    safe_primary_link: str | None,
    *,
    include_source_identity: bool = True,
) -> str:
    """Build the single provenance line, led by the source the entry came from.

    The feed's own title is preferred over a generic transport label. Repeated
    author, location, and category values are dropped so the footer does not
    repeat what the card body already says.
    """
    label = source_label(feed)
    if _comparable_name(source_title) == _comparable_name(entry.title):
        # A forum thread's feed is named after the thread the heading names.
        source_title = ""
    identity, identity_key = _footer_identity(label, source_title)
    author_key = entry.author.strip().casefold()
    parts: list[str] = [identity] if include_source_identity else []
    parts.extend(
        _footer_attribution(
            entry,
            author_key=author_key,
            identity_key=identity_key,
            label_key=label.casefold(),
            safe_primary_link=safe_primary_link,
        ),
    )
    known = {identity_key, label.casefold(), author_key}
    known.update(metric.value.strip().casefold() for metric in entry.source_metrics)
    parts.extend(
        _footer_categories(
            entry,
            known,
            names=(identity_key, label, feed.id, feed.name or "", source_title),
        ),
    )

    timestamp = _footer_timestamp(entry)
    line_budget = MAX_FOOTER_LINE_CHARACTERS - len(SUBTEXT_PREFIX)
    if timestamp is not None:
        # Reserve the tail so a long category list cannot crowd the time out.
        line_budget -= len(METADATA_SEPARATOR) + len(timestamp)

    line = _bounded_join(parts, line_budget)
    if line is None:
        line = (
            _truncate_rendered_text(label, max(0, line_budget))
            if include_source_identity
            else ""
        )
    if timestamp is not None:
        line = f"{line}{METADATA_SEPARATOR}{timestamp}" if line else timestamp
    return f"{SUBTEXT_PREFIX}{line}" if line else ""


def _footer_attribution(
    entry: EntryData,
    *,
    author_key: str,
    identity_key: str,
    label_key: str,
    safe_primary_link: str | None,
) -> list[str]:
    """Return the author and distinct discussion parts of the footer."""
    parts: list[str] = []
    if entry.author and not _duplicates_footer_identity(
        author_key,
        identity_key,
        label_key,
    ):
        parts.append(f"By {_escape_metadata_text(entry.author)}")
    return parts


def _link_buttons(
    entry: EntryData,
    safe_primary_link: str | None,
) -> dict[str, JSONValue] | None:
    """Return a row with a link button for the entry's discussion page.

    A button is easier to hit than a link in the footer's small print, and it
    keeps the footer to provenance. The heading already opens the entry itself.
    """
    url = _safe_markdown_url(entry.discussion_url) if entry.discussion_url else None
    if (
        url is None
        or len(url) > MAX_BUTTON_URL_CHARACTERS
        or _same_page(url, safe_primary_link)
    ):
        return None
    label = " ".join((entry.discussion_label or DISCUSSION_LABEL).split())
    button: dict[str, JSONValue] = {
        "label": label[:MAX_BUTTON_LABEL_CHARACTERS] or DISCUSSION_LABEL,
        "style": LINK_BUTTON_STYLE,
        "type": BUTTON_COMPONENT,
        "url": url,
    }
    if entry.discussion_label is None:
        button["emoji"] = {"name": DISCUSSION_EMOJI}
    return {"components": [button], "type": ACTION_ROW_COMPONENT}


def _comparable_name(text: str) -> str:
    """Return a name without case, spacing or punctuation, for comparisons."""
    return NON_ALPHANUMERIC.sub("", text.casefold())


def _name_words(text: str) -> set[str]:
    """Return a name's words, singular, so "Earthquakes" covers "earthquake"."""
    return {
        word.removesuffix("s") if len(word) > 3 else word
        for word in NON_ALPHANUMERIC.split(text.casefold())
        if word
    }


def _same_page(url: str, other: str | None) -> bool:
    """Report whether two links open the same page, ignoring any fragment.

    WordPress feeds point their comments link at the article's ``#respond``
    anchor, which is no discussion worth a second link.
    """
    if other is None:
        return False
    return url.partition("#")[0] == other.partition("#")[0]


def _footer_categories(
    entry: EntryData,
    known: set[str],
    *,
    names: Sequence[str] = (),
) -> list[str]:
    """Return categories not already present in the footer or card body.

    A category that only respells one of the feed's names, such as a
    subreddit's own name as its flair, is dropped too.
    """
    if entry.price_change_percentage is not None or entry.restocked:
        return []
    name_words = [_name_words(name) for name in names if name]
    parts: list[str] = []
    for category in entry.categories:
        key = category.strip().casefold()
        if not key or key in known:
            continue
        words = _name_words(category)
        if words and any(words <= name for name in name_words):
            continue
        known.add(key)
        parts.append(_escape_metadata_text(category))
    return parts


def _footer_timestamp(entry: EntryData) -> str | None:
    """Return the display timestamp, omitted for price and restock cards.

    Their timestamp is when the product was first listed, which reads as the
    age of the alert ("10 months ago") on a restock that just happened.
    """
    if entry.timestamp is None or entry.price_direction is not None or entry.restocked:
        return None
    return _truncate_rendered_text(
        _format_timestamp(entry.timestamp),
        MAX_FOOTER_TIMESTAMP_CHARACTERS,
    )


def _footer_identity(label: str, source_title: str) -> tuple[str, str]:
    """Return the displayed source identity and its raw comparison key."""
    title = source_title.strip()
    if not title:
        return label, label.casefold()
    title_key = title.casefold()
    label_key = label.casefold()
    if label_key in (title_key, "rss"):
        return _escape_metadata_text(title), title_key
    if title_key.startswith(f"{label_key} "):
        # "Pazar3 Laptops" already carries the provider name.
        return _escape_metadata_text(title), title_key
    return (
        f"{label}{METADATA_SEPARATOR}{_escape_metadata_text(title)}",
        f"{label_key}{METADATA_SEPARATOR}{title_key}",
    )


def _duplicates_footer_identity(
    author_key: str,
    identity_key: str,
    label_key: str,
) -> bool:
    if not author_key:
        return True
    if author_key in {identity_key, label_key}:
        return True
    return identity_key.startswith(f"{author_key} ") or identity_key.endswith(
        f" {author_key}",
    )


def _build_pwn_watch_footer(
    entry: EntryData,
    severity: str | None,
    safe_primary_link: str | None,
) -> str:
    timestamp = (
        _truncate_rendered_text(
            _format_timestamp(entry.timestamp),
            MAX_FOOTER_TIMESTAMP_CHARACTERS,
        )
        if entry.timestamp is not None
        else None
    )
    parts = ["pwn.watch"]
    if entry.author:
        parts.append(f"By {_escape_metadata_text(entry.author)}")
    safe_discussion_url = (
        _safe_markdown_url(entry.discussion_url) if entry.discussion_url else None
    )
    if safe_discussion_url is not None and safe_discussion_url != safe_primary_link:
        parts.append(f"[Discussion]({safe_discussion_url})")
    parts.extend(
        _escape_metadata_text(category)
        for category in entry.categories
        if severity is None or category.casefold() != severity
    )
    line_budget = MAX_FOOTER_LINE_CHARACTERS - len(SUBTEXT_PREFIX)
    if timestamp:
        line_budget -= len(METADATA_SEPARATOR) + len(timestamp)
    line = _bounded_join(parts, line_budget) or "pwn.watch"
    if timestamp:
        line = f"{line}{METADATA_SEPARATOR}{timestamp}"
    return f"{SUBTEXT_PREFIX}{line}"


def _bounded_join(
    parts: Sequence[str],
    budget: int,
    *,
    separator: str = METADATA_SEPARATOR,
) -> str | None:
    """Join what fits, dropping whole parts so Markdown is never cut mid-token."""
    if budget <= 0:
        return None
    kept: list[str] = []
    for part in parts:
        candidate = separator.join([*kept, part])
        if len(candidate) > budget:
            # Skip rather than stop: one overlong category should not cost the
            # reader every shorter one behind it.
            continue
        kept.append(part)
    if not kept:
        return None
    return separator.join(kept)


def _escape_markdown_link_text(text: str) -> str:
    return text.replace("\\", "\\\\").replace("[", "\\[").replace("]", "\\]")


def _is_safe_literal_link_label(text: str) -> bool:
    """Allow visible brackets only in conservative, balanced link labels."""
    if (
        "\\" in text
        or re.search(r"\]\s*\(", text)
        or re.search(r"<(?:https?://|www\.)", text, re.IGNORECASE)
    ):
        return False
    depth = 0
    for character in text:
        if character == "[":
            depth += 1
        elif character == "]":
            depth -= 1
            if depth < 0:
                return False
    return depth == 0


def _escape_markdown_text(text: str) -> str:
    escaped = text.replace("\\", "\\\\")
    for character in ("`", "*", "_", "~", "|", ">", "[", "]", "(", ")"):
        escaped = escaped.replace(character, f"\\{character}")
    return escaped


def _escape_metadata_text(text: str) -> str:
    # Metadata is single-line by contract. A line break would close the "-# "
    # subtext block, letting feed text open a heading of its own inside the
    # card, so every break becomes a space before anything else is escaped.
    single_line = LINE_BREAK.sub(" ", text)
    return _escape_markdown_text(
        BARE_LINK_PREFIX.sub(
            lambda match: f"{match.group(0)[0]}{ZERO_WIDTH_SPACE}{match.group(0)[1:]}",
            single_line,
        ),
    )


def _thumbnail_description(title: str) -> str:
    # Runs of spaces, such as Neptun's leading space after "Price drop: ",
    # collapse to one.
    title = " ".join(LINE_BREAK.sub(" ", title).split()) or UNTITLED_ENTRY
    return _truncate_rendered_text(
        title,
        MAX_THUMBNAIL_DESCRIPTION_CHARACTERS,
    )


def _truncate_escaped_text(
    text: str,
    max_length: int,
    escape: Callable[[str], str],
) -> str:
    escaped = escape(text)
    if len(escaped) <= max_length:
        return escaped
    if max_length <= len(ELLIPSIS):
        return ELLIPSIS[:max_length]

    low = 0
    high = len(text)
    best = ELLIPSIS
    while low <= high:
        midpoint = (low + high) // 2
        candidate = escape(text[:midpoint]) + ELLIPSIS
        if len(candidate) <= max_length:
            best = candidate
            low = midpoint + 1
        else:
            high = midpoint - 1
    return best


def _truncate_description(text: str, max_length: int) -> str:
    """Bound a description at a word boundary when one is available."""
    if len(text) <= max_length:
        return text
    if max_length <= len(ELLIPSIS):
        return ELLIPSIS[:max_length]
    cut = text[: max_length - len(ELLIPSIS)].rstrip("\\")
    boundary = cut.rfind(" ")
    if boundary > max_length // 2:
        cut = cut[:boundary].rstrip(" .,;:!?-")
    return cut + ELLIPSIS


def _truncate_rendered_text(text: str, max_length: int) -> str:
    if len(text) <= max_length:
        return text
    if max_length <= len(ELLIPSIS):
        return ELLIPSIS[:max_length]
    return text[: max_length - len(ELLIPSIS)].rstrip("\\") + ELLIPSIS


def _safe_markdown_url(url: str) -> str | None:
    normalized_url = normalize_http_url(url)
    if normalized_url is None:
        return None
    return quote(normalized_url, safe=":/?#[]@!$&'*+,;=%-._~")


def _safe_remote_media_url(url: str) -> str | None:
    normalized_url = normalize_remote_media_url(url)
    if normalized_url is None:
        return None
    quoted_url = quote(normalized_url, safe=":/?#[]@!$&'*+,;=%-._~")
    return quoted_url if len(quoted_url) <= MAX_HTTP_URL_LENGTH else None


def _format_timestamp(timestamp: str) -> str:
    try:
        published_at = datetime.fromisoformat(timestamp)
    except ValueError:
        return _escape_metadata_text(timestamp)
    if published_at.tzinfo is None:
        published_at = published_at.replace(tzinfo=UTC)
    return f"<t:{int(published_at.timestamp())}:R>"
