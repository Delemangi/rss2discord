"""Tidy RSS summaries and bylines into text that reads well on a card."""

import re
from datetime import datetime
from typing import Final

# WordPress appends "The post <title> appeared first on <site>." to every summary.
WORDPRESS_FOOTER: Final = re.compile(
    r"\s*The post .{1,500}? appeared first on [^\n]{1,200}?\.?\s*$",
    re.DOTALL,
)
# Git commit trailers say who else touched a commit, not what it changed.
GIT_TRAILER: Final = re.compile(
    r"^(?:Co-authored-by|Signed-off-by|Reviewed-by|Acked-by|Tested-by|"
    r"Reported-by|Helped-by|Change-Id|\w+-Session):.*$",
    re.IGNORECASE | re.MULTILINE,
)
ISO_TIMESTAMP: Final = re.compile(
    r"\b\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d{1,6})?(?:Z|[+-]\d{2}:\d{2})",
)
# Lines starting like these belong to a list, a quote or code; never join them.
# "Key: value" lines are a list without bullets.
STRUCTURED_LINE: Final = re.compile(
    r"^(?:[-*+>#|`]|\d{1,3}[.)]\s|\s|[\w][\w .-]{0,30}:\s)",
)
# Plain-text sources such as git commits and security notices wrap their lines
# at roughly 72 to 80 columns, which Discord then breaks a second time.
MIN_WRAPPED_LINE: Final = 40
MAX_WRAPPED_LINE: Final = 80
# A summary longer than this carries more than the title, whatever its words.
MAX_REDUNDANT_SUMMARY: Final = 120
FILLER_WORDS: Final = frozenset({"release", "released", "tag", "version"})
WORD: Final = re.compile(r"\w+")
EMAIL_IN_BRACKETS: Final = re.compile(r"\s*[(<]\s*[^()<>\s@]+@[^()<>\s]+\s*[)>]")
EMAIL_WITH_NAME: Final = re.compile(
    r"^\s*[^()\s@]+@[^()\s]+\s*\((?P<name>[^()]+)\)\s*$",
)


def tidy_description(title: str, text: str) -> str:
    """Return the summary without boilerplate, wrapping or a repeated title."""
    text = WORDPRESS_FOOTER.sub("", text)
    text = GIT_TRAILER.sub("", text)
    text = "\n".join(_tidy_line(line) for line in text.splitlines())
    text = re.sub(r"\n{3,}", "\n\n", text).strip()
    text = _unwrap_paragraphs(text)
    text = ISO_TIMESTAMP.sub(_discord_timestamp, text)
    if _repeats_title(title, text):
        return ""
    return text


def display_author(author: str) -> str:
    """Return a byline without the email address some feeds put in it."""
    named = EMAIL_WITH_NAME.match(author)
    if named is not None:
        return named.group("name").strip()
    return EMAIL_IN_BRACKETS.sub("", author).strip()


def _tidy_line(line: str) -> str:
    """Drop the indentation HTML templates leave, but keep nested list items."""
    stripped = line.strip()
    if stripped[:2] in {"- ", "* ", "+ "} and line[:1].isspace():
        return line.rstrip()
    return stripped


def _unwrap_paragraphs(text: str) -> str:
    return "\n\n".join(_unwrap_paragraph(paragraph) for paragraph in text.split("\n\n"))


def _unwrap_paragraph(paragraph: str) -> str:
    lines = paragraph.split("\n")
    if len(lines) < 2:
        return paragraph
    if any(STRUCTURED_LINE.match(line) for line in lines):
        return paragraph
    if not all(
        MIN_WRAPPED_LINE <= len(line) <= MAX_WRAPPED_LINE for line in lines[:-1]
    ):
        return paragraph
    return " ".join(lines)


def _discord_timestamp(match: re.Match[str]) -> str:
    try:
        return f"<t:{int(datetime.fromisoformat(match.group(0)).timestamp())}:f>"
    except ValueError, OverflowError, OSError:
        return match.group(0)


def _repeats_title(title: str, text: str) -> bool:
    """Report whether a short summary only restates the title.

    Release feeds often summarise "v1.2.3" as "Release 1.2.3" or "v1.2.3 tag".
    """
    if not text or len(text) > MAX_REDUNDANT_SUMMARY:
        return False
    summary_words = _words(text) - FILLER_WORDS
    return not summary_words or summary_words <= _words(title)


def _words(text: str) -> set[str]:
    words: set[str] = set()
    for word in WORD.findall(text.casefold()):
        # "v1" and "1" name the same version.
        words.add(word[1:] if word[:1] == "v" and word[1:].isdigit() else word)
    return words
