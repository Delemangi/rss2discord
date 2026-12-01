"""Shared normalization for HTML-derived display text in store catalogs."""

from __future__ import annotations

from html import unescape


def normalize_display_text(value: str) -> str:
    """Collapse HTML entities, non-printable characters, and whitespace."""
    printable = "".join(
        character if character.isprintable() else " " for character in unescape(value)
    )
    return " ".join(printable.split())


def require_display_text(value: str) -> str:
    """Return normalized display text, rejecting an empty result."""
    normalized = normalize_display_text(value)
    if not normalized:
        msg = "display text must not be empty"
        raise ValueError(msg)
    return normalized
