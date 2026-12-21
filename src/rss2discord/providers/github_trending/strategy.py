"""GitHub Trending repository discovery."""

from collections.abc import Callable
from typing import final, override

from rss2discord.models import EntryData, EntryId, SourceMetric
from rss2discord.providers.github_trending.bounds import (
    GITHUB_AVATAR_URL,
    GITHUB_ORIGIN,
    GITHUB_TRENDING_LABEL,
)
from rss2discord.providers.github_trending.catalog import GitHubTrendingClient
from rss2discord.providers.github_trending.models import TrendingRepository
from rss2discord.transports.base import ScraperStrategy


@final
class GitHubTrendingStrategy(ScraperStrategy):
    """Announce each repository the first time it appears on the page."""

    seed_existing_on_first_fetch = True
    require_entries_for_initialization = True
    # The page does not say when a repository started trending.
    allow_missing_timestamp_after_complete_baseline = True

    def __init__(
        self,
        is_shutdown_requested: Callable[[], bool] = lambda: False,
    ) -> None:
        self._is_shutdown_requested = is_shutdown_requested

    @override
    def fetch_entries(self, url: str) -> tuple[list[TrendingRepository], str]:
        repositories = GitHubTrendingClient().fetch_repositories(
            url,
            self._is_shutdown_requested,
        )
        # Entries post in order, so the top-ranked repository goes last.
        return list(reversed(repositories)), GITHUB_TRENDING_LABEL

    @override
    def get_entry_id(self, entry: TrendingRepository) -> EntryId:
        # GitHub names are case-insensitive.
        return EntryId(entry.full_name.casefold())

    @override
    def get_entry_data(self, entry: TrendingRepository) -> EntryData:
        metrics = (
            ("Gained", entry.gained),
            ("Stars", entry.stars),
            ("Language", entry.language),
        )
        return EntryData(
            title=entry.full_name,
            link=f"{GITHUB_ORIGIN}/{entry.full_name}",
            description=entry.description,
            author="",
            timestamp=None,
            image_url=GITHUB_AVATAR_URL.format(owner=entry.owner),
            source_metrics=tuple(
                SourceMetric(label, value) for label, value in metrics if value
            ),
            accent_color=entry.language_color,
        )
