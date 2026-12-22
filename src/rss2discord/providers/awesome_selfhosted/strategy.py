"""Awesome-Selfhosted app discovery."""

from collections.abc import Callable
from typing import final, override

from rss2discord.models import EntryData, EntryId, SourceMetric
from rss2discord.providers.awesome_selfhosted.bounds import AWESOME_SELFHOSTED_LABEL
from rss2discord.providers.awesome_selfhosted.catalog import AwesomeSelfhostedClient
from rss2discord.providers.awesome_selfhosted.models import SelfHostedApp
from rss2discord.transports.base import ScraperStrategy


@final
class AwesomeSelfhostedStrategy(ScraperStrategy):
    """Announce each app added to the curated list."""

    seed_existing_on_first_fetch = True
    require_entries_for_initialization = True
    # The list does not say when an app was added.
    allow_missing_timestamp_after_complete_baseline = True

    def __init__(
        self,
        is_shutdown_requested: Callable[[], bool] = lambda: False,
    ) -> None:
        self._is_shutdown_requested = is_shutdown_requested

    @override
    def fetch_entries(self, url: str) -> tuple[list[SelfHostedApp], str]:
        apps = AwesomeSelfhostedClient().fetch_apps(url, self._is_shutdown_requested)
        return list(apps), AWESOME_SELFHOSTED_LABEL

    @override
    def get_entry_id(self, entry: SelfHostedApp) -> EntryId:
        return EntryId(entry.name.casefold())

    @override
    def get_entry_data(self, entry: SelfHostedApp) -> EntryData:
        metrics = [
            SourceMetric("Category", entry.category),
            SourceMetric("License", entry.license),
            SourceMetric("Platform", entry.platform.replace("/", ", ")),
        ]
        if entry.needs_proprietary_service:
            metrics.append(SourceMetric("Requires", "A proprietary service"))
        return EntryData(
            title=entry.name,
            link=entry.url,
            description=entry.description,
            author="",
            timestamp=None,
            discussion_url=entry.source_url,
            discussion_label="Source code",
            source_metrics=tuple(metrics),
        )
