"""Show HN posts that reached a minimum number of points."""

from __future__ import annotations

from collections.abc import Callable
from typing import final, override

from rss2discord.models import EntryData, EntryId
from rss2discord.providers.show_hn.catalog import (
    SHOW_HN_LABEL,
    ShowHnPost,
    fetch_show_hn_posts,
)
from rss2discord.transports.base import ScraperStrategy
from rss2discord.url_normalization import normalize_http_url


@final
class ShowHnStrategy(ScraperStrategy):
    seed_existing_on_first_fetch = True

    def __init__(
        self,
        is_shutdown_requested: Callable[[], bool] = lambda: False,
    ) -> None:
        self._is_shutdown_requested = is_shutdown_requested

    @override
    def fetch_entries(self, url: str) -> tuple[list[ShowHnPost], str]:
        posts = fetch_show_hn_posts(url, self._is_shutdown_requested)
        return sorted(posts, key=lambda post: post.created_at), SHOW_HN_LABEL

    @override
    def get_entry_id(self, entry: ShowHnPost) -> EntryId:
        return EntryId(entry.discussion_url)

    @override
    def get_entry_data(self, entry: ShowHnPost) -> EntryData:
        link = normalize_http_url(entry.url) if entry.url else None
        return EntryData(
            title=entry.title,
            link=link or entry.discussion_url,
            description="",
            author=entry.author,
            timestamp=entry.created_at.isoformat(),
            discussion_url=entry.discussion_url,
        )
