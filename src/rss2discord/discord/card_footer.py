"""Footer, attribution and link buttons for entry cards."""

import re
from collections.abc import Sequence
from typing import Final

from rss2discord.configuration import FeedConfig
from rss2discord.discord.card_spec import (
    ACTION_ROW_COMPONENT,
    BUTTON_COMPONENT,
    LINK_BUTTON_STYLE,
    MAX_BUTTON_LABEL_CHARACTERS,
    MAX_BUTTON_URL_CHARACTERS,
    MAX_FOOTER_LINE_CHARACTERS,
    METADATA_SEPARATOR,
    SUBTEXT_PREFIX,
    JSONValue,
)
from rss2discord.discord.card_text import (
    bounded_join,
    escape_metadata_text,
    format_timestamp,
    safe_markdown_url,
    truncate_rendered_text,
)
from rss2discord.discord.source_labels import source_label
from rss2discord.models import (
    EntryData,
)

DISCUSSION_LABEL: Final = "Discussion"
DISCUSSION_EMOJI: Final = "\N{SPEECH BALLOON}"
NON_ALPHANUMERIC: Final[re.Pattern[str]] = re.compile(r"[\W_]+")
# A well-formed <t:...:R> is tiny; this only bounds unparseable timestamps,
# which fall back to being echoed verbatim.
MAX_FOOTER_TIMESTAMP_CHARACTERS: Final = 128


def build_footer(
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

    line = bounded_join(parts, line_budget)
    if line is None:
        line = (
            truncate_rendered_text(label, max(0, line_budget))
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
        parts.append(f"By {escape_metadata_text(entry.author)}")
    return parts


def link_buttons(
    entry: EntryData,
    safe_primary_link: str | None,
) -> dict[str, JSONValue] | None:
    """Return a row with a link button for the entry's discussion page.

    A button is easier to hit than a link in the footer's small print, and it
    keeps the footer to provenance. The heading already opens the entry itself.
    """
    url = safe_markdown_url(entry.discussion_url) if entry.discussion_url else None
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
        parts.append(escape_metadata_text(category))
    return parts


def _footer_timestamp(entry: EntryData) -> str | None:
    """Return the display timestamp, omitted for price and restock cards.

    Their timestamp is when the product was first listed, which reads as the
    age of the alert ("10 months ago") on a restock that just happened.
    """
    if entry.timestamp is None or entry.price_direction is not None or entry.restocked:
        return None
    return truncate_rendered_text(
        format_timestamp(entry.timestamp),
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
        return escape_metadata_text(title), title_key
    if title_key.startswith(f"{label_key} "):
        # "Pazar3 Laptops" already carries the provider name.
        return escape_metadata_text(title), title_key
    return (
        f"{label}{METADATA_SEPARATOR}{escape_metadata_text(title)}",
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


def build_pwn_watch_footer(
    entry: EntryData,
    severity: str | None,
    safe_primary_link: str | None,
) -> str:
    timestamp = (
        truncate_rendered_text(
            format_timestamp(entry.timestamp),
            MAX_FOOTER_TIMESTAMP_CHARACTERS,
        )
        if entry.timestamp is not None
        else None
    )
    parts = ["pwn.watch"]
    if entry.author:
        parts.append(f"By {escape_metadata_text(entry.author)}")
    parts.extend(
        escape_metadata_text(category)
        for category in entry.categories
        if severity is None or category.casefold() != severity
    )
    line_budget = MAX_FOOTER_LINE_CHARACTERS - len(SUBTEXT_PREFIX)
    if timestamp:
        line_budget -= len(METADATA_SEPARATOR) + len(timestamp)
    line = bounded_join(parts, line_budget) or "pwn.watch"
    if timestamp:
        line = f"{line}{METADATA_SEPARATOR}{timestamp}"
    return f"{SUBTEXT_PREFIX}{line}"
