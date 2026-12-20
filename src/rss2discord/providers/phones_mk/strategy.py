"""Phones.mk new-model discovery."""

from collections.abc import Callable
from typing import final, override

from rss2discord.models import EntryData, EntryId, SourceMetric
from rss2discord.price_amount import format_mkd
from rss2discord.providers.phones_mk.bounds import PHONES_MK_LABEL
from rss2discord.providers.phones_mk.catalog import PhonesMkCatalogClient
from rss2discord.providers.phones_mk.models import PhonesMkModel
from rss2discord.transports.base import ScraperStrategy


@final
class PhonesMkStrategy(ScraperStrategy):
    """Announce device models newly listed by Macedonian shops."""

    seed_existing_on_first_fetch = True
    require_entries_for_initialization = True

    def __init__(
        self,
        is_shutdown_requested: Callable[[], bool] = lambda: False,
    ) -> None:
        self._is_shutdown_requested = is_shutdown_requested

    @override
    def fetch_entries(self, url: str) -> tuple[list[PhonesMkModel], str]:
        models = PhonesMkCatalogClient().fetch_latest_products(
            url,
            self._is_shutdown_requested,
        )
        # The listing is newest first; deliver the oldest new model first.
        return list(reversed(models)), PHONES_MK_LABEL

    @override
    def get_entry_id(self, entry: PhonesMkModel) -> EntryId:
        return EntryId(entry.model_id)

    @override
    def get_entry_data(self, entry: PhonesMkModel) -> EntryData:
        return EntryData(
            title=entry.name,
            link=entry.url,
            description="",
            author="",
            timestamp=entry.observed_at.isoformat(),
            image_url=entry.image_url,
            source_metrics=phones_mk_metrics(
                entry,
                SourceMetric("From", format_mkd(entry.price)),
            ),
        )


def phones_mk_metrics(
    model: PhonesMkModel,
    *leading: SourceMetric,
) -> tuple[SourceMetric, ...]:
    """Return the leading price metrics followed by the offer count."""
    return (*leading, SourceMetric("Offers", str(model.offers)))
