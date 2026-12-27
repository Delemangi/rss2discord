"""Build the Components V2 card payload for one entry."""

import re
from dataclasses import replace
from typing import Final

from rss2discord.configuration import FeedConfig
from rss2discord.discord.card_footer import (
    build_footer,
    build_pwn_watch_footer,
    link_buttons,
)
from rss2discord.discord.card_metrics import (
    build_metrics,
    metrics_with_price_details,
)
from rss2discord.discord.card_spec import (
    CONTAINER_COMPONENT,
    DEAL_ACCENT_COLOR,
    DEFAULT_ACCENT_COLOR,
    ELLIPSIS,
    IS_COMPONENTS_V2,
    LINE_BREAK,
    MAX_DESCRIPTION_CHARACTERS,
    MAX_HEADING_CHARACTERS,
    MAX_HEADING_TITLE_CHARACTERS,
    MAX_TEXT_DISPLAY_CHARACTERS,
    MEDIA_GALLERY_COMPONENT,
    PRICE_DECREASE_ACCENT_COLOR,
    PRICE_INCREASE_ACCENT_COLOR,
    SECTION_COMPONENT,
    SEPARATOR_COMPONENT,
    TEXT_DISPLAY_COMPONENT,
    THUMBNAIL_COMPONENT,
    UNTITLED_ENTRY,
    JSONValue,
)
from rss2discord.discord.card_text import (
    escape_markdown_link_text,
    is_safe_literal_link_label,
    safe_markdown_url,
    safe_remote_media_url,
    thumbnail_description,
    truncate_description,
    truncate_escaped_text,
    without_broken_characters,
)
from rss2discord.discord.image_urls import is_unavailable_image
from rss2discord.discord.price_text import tidy_prices
from rss2discord.discord.pwn_watch import (
    is_pwn_watch_feed,
    present_pwn_watch,
    severity_color,
)
from rss2discord.discord.shop_comparison import build_shop_comparison
from rss2discord.models import (
    EntryData,
    PriceDirection,
)

# A shorter title, such as "v1" or "Sale", may open a description by chance.
MIN_REPEATED_TITLE_CHARACTERS: Final = 12
MAX_MEDIA_GALLERY_ITEMS: Final = 10
SEPARATOR_SPACING_COMPACT: Final = 1
ATTACHMENT_FILENAMES: Final = frozenset(
    {
        "product-image.gif",
        "product-image.jpg",
        "product-image.png",
        "product-image.webp",
    },
)

__all__ = ["JSONValue", "build_components_v2_payload"]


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
    entry = replace(
        entry,
        title=without_broken_characters(entry.title),
        description=without_broken_characters(entry.description),
    )
    link = safe_markdown_url(entry.link)
    pwn_watch = is_pwn_watch_feed(feed.strategy, feed.url)
    presentation = (
        present_pwn_watch(entry.title, entry.description) if pwn_watch else None
    )
    title = entry.title
    if presentation is not None:
        title = presentation.title
    elif entry.deal_reason is not None:
        title = f"Great deal: {entry.title}"
    elif entry.price_direction is PriceDirection.DECREASE:
        title = f"Price drop: {entry.title}"
    elif entry.price_direction is PriceDirection.INCREASE:
        title = f"Price rise: {entry.title}"
    heading = _build_heading(title, link)
    severity = presentation.severity if presentation is not None else None
    badge = _badge(severity, entry.deal_reason)
    metrics_with_details, headline_discount_badge = metrics_with_price_details(entry)
    metrics = build_metrics(
        metrics_with_details,
        entry,
        headline_suffix=headline_discount_badge,
    )
    footer = (
        build_pwn_watch_footer(entry, severity, link)
        if pwn_watch
        else build_footer(
            entry,
            feed,
            source_title,
            link,
            include_source_identity=include_source_identity,
        )
    )
    other_shops = build_shop_comparison(entry.other_shops)
    description = truncate_description(
        presentation.description
        if presentation is not None
        else _without_leading_title(entry.description, entry.title),
        max(
            0,
            _description_budget(heading, metrics, footer)
            - (len(badge) if badge else 0)
            - (len(other_shops) if other_shops else 0),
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
    if other_shops is not None:
        container_components.append(_text_display(other_shops))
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
    buttons = link_buttons(entry, link)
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
                    "description": thumbnail_description(title),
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


def _badge(severity: str | None, deal_reason: str | None) -> str | None:
    if severity:
        return f"**{severity.upper()} SEVERITY**"
    if deal_reason is not None:
        return f"🔥 **{tidy_prices(deal_reason)}**"
    return None


def _accent_color(feed: FeedConfig, entry: EntryData) -> int:
    """Direction wins over the feed's colour: which way the price moved is the
    whole point of the alert, and matters more than per-feed branding. A deal
    outranks both, since it is the rarest and most actionable alert."""
    if entry.deal_reason is not None:
        return DEAL_ACCENT_COLOR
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
    if not entry.image_url or is_unavailable_image(entry.image_url):
        return None
    return safe_remote_media_url(entry.image_url)


def _build_media_gallery(
    image_urls: tuple[str, ...],
    title: str,
) -> dict[str, JSONValue] | None:
    """Build a Discord Media Gallery component from up to ten safe URLs."""
    if not image_urls:
        return None
    description = thumbnail_description(title)
    seen: set[str] = set()
    items: list[JSONValue] = []
    for url in image_urls:
        if len(items) >= MAX_MEDIA_GALLERY_ITEMS:
            break
        safe_url = safe_remote_media_url(url)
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
    if [_comparable_word(word) for word in description.split()] == title_words:
        return ""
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
    literal_label = safe_link is not None and is_safe_literal_link_label(title)
    escape = (lambda value: value) if literal_label else escape_markdown_link_text
    escaped = escape(title)
    if len(escaped) > MAX_HEADING_TITLE_CHARACTERS:
        escaped = truncate_escaped_text(
            title,
            MAX_HEADING_TITLE_CHARACTERS,
            escape,
        )
    if literal_label and not is_safe_literal_link_label(
        escaped.removesuffix(ELLIPSIS),
    ):
        escaped = truncate_escaped_text(
            title,
            MAX_HEADING_TITLE_CHARACTERS,
            escape_markdown_link_text,
        )
    if safe_link is not None:
        # Link only when the whole construct fits: truncating a Markdown link
        # would leave a mangled URL or broken syntax behind.
        linked = f"## [{escaped}]({safe_link})"
        if len(linked) <= MAX_HEADING_CHARACTERS:
            return linked
    return f"## {escaped}"
