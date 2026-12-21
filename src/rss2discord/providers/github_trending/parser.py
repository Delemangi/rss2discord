"""Parse the repository cards of a GitHub Trending page."""

from __future__ import annotations

import logging
import re
from typing import Final

from bs4 import BeautifulSoup, Tag

from rss2discord.fetch_errors import FeedFetchError
from rss2discord.providers.github_trending.bounds import GITHUB_TRENDING_LABEL
from rss2discord.providers.github_trending.models import TrendingRepository

_REPOSITORY_PATH_RE: Final = re.compile(
    r"/([A-Za-z0-9][A-Za-z0-9_-]{0,99})/([A-Za-z0-9._-]{1,100})",
)
_COUNT_RE: Final = re.compile(r"[\d,]{1,15}", re.ASCII)
_GAINED_RE: Final = re.compile(
    r"([\d,]{1,15}) stars? (today|this week|this month)",
    re.ASCII,
)
_COLOR_RE: Final = re.compile(r"background-color:\s*#([0-9A-Fa-f]{6})\b")

logger = logging.getLogger(__name__)


def parse_trending_page(content: bytes) -> tuple[TrendingRepository, ...]:
    """Return the listed repositories in rank order."""
    document = BeautifulSoup(content, "html.parser")
    cards = document.select("article.Box-row")
    if not cards:
        # GitHub shows this notice when nothing trends for a language.
        if "any trending repositories" in _text(document.select_one(".blankslate")):
            return ()
        raise FeedFetchError(GITHUB_TRENDING_LABEL, "InvalidPage")
    parsed = [_parse_card(card) for card in cards]
    valid = [item for item in parsed if item is not None]
    if not valid:
        raise FeedFetchError(GITHUB_TRENDING_LABEL, "InvalidPage")
    if skipped := len(parsed) - len(valid):
        logger.warning("Skipped %d malformed GitHub Trending cards", skipped)
    unique: dict[str, TrendingRepository] = {}
    for repository in valid:
        unique.setdefault(repository.full_name.casefold(), repository)
    return tuple(unique.values())


def _parse_card(card: Tag) -> TrendingRepository | None:
    link = card.select_one("h2 a[href]")
    if link is None:
        return None
    path = _REPOSITORY_PATH_RE.fullmatch(str(link["href"]))
    if path is None:
        return None
    stars = _COUNT_RE.fullmatch(_text(card.select_one('a[href$="/stargazers"]')))
    gained = _GAINED_RE.search(_text(card.select_one("span.float-sm-right")))
    return TrendingRepository(
        owner=path[1],
        name=path[2],
        description=_text(card.select_one(":scope > p")),
        language=_text(card.select_one('[itemprop="programmingLanguage"]')) or None,
        language_color=_language_color(card),
        stars=stars[0] if stars else None,
        gained=f"{gained[1]} {gained[2]}" if gained else None,
    )


def _language_color(card: Tag) -> int | None:
    dot = card.select_one(".repo-language-color[style]")
    if dot is None:
        return None
    color = _COLOR_RE.search(str(dot["style"]))
    return int(color[1], 16) if color else None


def _text(node: Tag | None) -> str:
    return " ".join(node.get_text(" ").split()) if node else ""
