"""Escaping, truncation and URL safety for card text."""

import re
from collections.abc import Callable, Sequence
from datetime import UTC, date, datetime, time
from typing import Final
from urllib.parse import quote

from rss2discord.discord.card_spec import (
    ELLIPSIS,
    LINE_BREAK,
    MAX_THUMBNAIL_DESCRIPTION_CHARACTERS,
    METADATA_SEPARATOR,
    UNTITLED_ENTRY,
    ZERO_WIDTH_SPACE,
)
from rss2discord.url_normalization import (
    MAX_HTTP_URL_LENGTH,
    normalize_http_url,
    normalize_remote_media_url,
)

BARE_LINK_PREFIX: Final[re.Pattern[str]] = re.compile(
    r"\b(?:https?://|www\.)",
    re.IGNORECASE,
)

# What a source leaves of an emoji it cannot store.
BROKEN_CHARACTERS: Final[re.Pattern[str]] = re.compile("(?:\ufffd[\ufe0f\u200d]*)+")


def bounded_join(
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


def escape_markdown_link_text(text: str) -> str:
    return text.replace("\\", "\\\\").replace("[", "\\[").replace("]", "\\]")


def is_safe_literal_link_label(text: str) -> bool:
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


def escape_metadata_text(text: str) -> str:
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


def thumbnail_description(title: str) -> str:
    # Runs of spaces, such as Neptun's leading space after "Price drop: ",
    # collapse to one.
    title = " ".join(LINE_BREAK.sub(" ", title).split()) or UNTITLED_ENTRY
    return truncate_rendered_text(
        title,
        MAX_THUMBNAIL_DESCRIPTION_CHARACTERS,
    )


def truncate_escaped_text(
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


def truncate_description(text: str, max_length: int) -> str:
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


def truncate_rendered_text(text: str, max_length: int) -> str:
    if len(text) <= max_length:
        return text
    if max_length <= len(ELLIPSIS):
        return ELLIPSIS[:max_length]
    return text[: max_length - len(ELLIPSIS)].rstrip("\\") + ELLIPSIS


def safe_markdown_url(url: str) -> str | None:
    normalized_url = normalize_http_url(url)
    if normalized_url is None:
        return None
    return quote(normalized_url, safe=":/?#[]@!$&'*+,;=%-._~")


def safe_remote_media_url(url: str) -> str | None:
    normalized_url = normalize_remote_media_url(url)
    if normalized_url is None:
        return None
    quoted_url = quote(normalized_url, safe=":/?#[]@!$&'*+,;=%-._~")
    return quoted_url if len(quoted_url) <= MAX_HTTP_URL_LENGTH else None


def without_broken_characters(text: str) -> str:
    return BROKEN_CHARACTERS.sub("", text)


def format_day(text: str, *, end_of_day: bool) -> str | None:
    """Return a plain ISO date as a relative timestamp, or ``None``."""
    try:
        day = date.fromisoformat(text)
    except ValueError:
        return None
    moment = datetime.combine(day, time.max if end_of_day else time.min, UTC)
    return f"<t:{int(moment.timestamp())}:R>"


def format_timestamp(timestamp: str) -> str:
    try:
        published_at = datetime.fromisoformat(timestamp)
    except ValueError:
        return escape_metadata_text(timestamp)
    if published_at.tzinfo is None:
        published_at = published_at.replace(tzinfo=UTC)
    return f"<t:{int(published_at.timestamp())}:R>"
