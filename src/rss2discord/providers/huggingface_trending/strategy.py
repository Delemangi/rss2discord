"""Hugging Face trending model discovery."""

from collections.abc import Callable
from typing import final, override

from rss2discord.models import EntryData, EntryId, SourceMetric
from rss2discord.providers.huggingface_trending.bounds import (
    HUGGINGFACE_AVATAR_URL,
    HUGGINGFACE_ORIGIN,
    HUGGINGFACE_TRENDING_LABEL,
)
from rss2discord.providers.huggingface_trending.catalog import (
    HuggingFaceTrendingClient,
)
from rss2discord.providers.huggingface_trending.models import TrendingModel
from rss2discord.transports.base import ScraperStrategy


@final
class HuggingFaceTrendingStrategy(ScraperStrategy):
    """Announce each model the first time it trends."""

    seed_existing_on_first_fetch = True
    require_entries_for_initialization = True
    # The API does not say when a model started trending.
    allow_missing_timestamp_after_complete_baseline = True

    def __init__(
        self,
        is_shutdown_requested: Callable[[], bool] = lambda: False,
    ) -> None:
        self._is_shutdown_requested = is_shutdown_requested

    @override
    def fetch_entries(self, url: str) -> tuple[list[TrendingModel], str]:
        models = HuggingFaceTrendingClient().fetch_models(
            url,
            self._is_shutdown_requested,
        )
        # Entries post in order, so the top-ranked model goes last.
        return list(reversed(models)), HUGGINGFACE_TRENDING_LABEL

    @override
    def get_entry_id(self, entry: TrendingModel) -> EntryId:
        return EntryId(entry.id)

    @override
    def get_entry_data(self, entry: TrendingModel) -> EntryData:
        task = entry.task.replace("-", " ").capitalize() if entry.task else None
        metrics = (
            ("Task", task),
            ("Likes", f"{entry.likes:,}"),
            ("Downloads", f"{entry.downloads:,}"),
            ("License", entry.license),
            ("Fine-tuned from", entry.finetuned_from),
            ("Access", "On request" if entry.gated else None),
        )
        return EntryData(
            title=entry.id,
            link=f"{HUGGINGFACE_ORIGIN}/{entry.id}",
            description="",
            author="",
            timestamp=None,
            image_url=HUGGINGFACE_AVATAR_URL.format(owner=entry.owner),
            source_metrics=tuple(
                SourceMetric(label, value) for label, value in metrics if value
            ),
        )
