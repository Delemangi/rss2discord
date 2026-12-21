"""CISA Known Exploited Vulnerabilities discovery."""

from collections.abc import Callable
from datetime import UTC, datetime, time
from typing import final, override

from rss2discord.models import EntryData, EntryId, SourceMetric
from rss2discord.providers.cisa_kev.bounds import (
    CISA_KEV_COLOR,
    CISA_KEV_DETAIL_URL,
    CISA_KEV_LABEL,
    CISA_KEV_RANSOMWARE_COLOR,
    CISA_KEV_RECENT_ENTRIES,
)
from rss2discord.providers.cisa_kev.catalog import CisaKevClient
from rss2discord.providers.cisa_kev.models import KevEntry
from rss2discord.transports.base import ScraperStrategy


@final
class CisaKevStrategy(ScraperStrategy):
    """Announce vulnerabilities CISA adds to its known-exploited catalog."""

    seed_existing_on_first_fetch = True
    require_entries_for_initialization = True

    def __init__(
        self,
        is_shutdown_requested: Callable[[], bool] = lambda: False,
    ) -> None:
        self._is_shutdown_requested = is_shutdown_requested
        self._released_at: datetime | None = None

    @override
    def fetch_entries(self, url: str) -> tuple[list[KevEntry], str]:
        catalog = CisaKevClient().fetch_catalog(url, self._is_shutdown_requested)
        self._released_at = catalog.released_at
        recent = sorted(
            catalog.entries,
            key=lambda entry: (entry.date_added, entry.cve_id),
        )[-CISA_KEV_RECENT_ENTRIES:]
        return recent, CISA_KEV_LABEL

    @override
    def get_entry_id(self, entry: KevEntry) -> EntryId:
        return EntryId(entry.cve_id)

    @override
    def get_entry_data(self, entry: KevEntry) -> EntryData:
        ransomware = entry.ransomware.casefold() == "known"
        metrics = [
            SourceMetric("Vendor", entry.vendor),
            SourceMetric("Product", entry.product),
            SourceMetric("Added", entry.date_added.isoformat()),
        ]
        if entry.due_date is not None:
            metrics.append(SourceMetric("Due", entry.due_date.isoformat()))
        if ransomware:
            metrics.append(SourceMetric("Ransomware", "Known use"))
        return EntryData(
            title=f"{entry.cve_id}: {entry.name}",
            link=CISA_KEV_DETAIL_URL.format(cve_id=entry.cve_id),
            description=entry.description,
            author="",
            timestamp=self._timestamp(entry).isoformat(),
            source_metrics=tuple(metrics),
            accent_color=CISA_KEV_RANSOMWARE_COLOR if ransomware else CISA_KEV_COLOR,
        )

    def _timestamp(self, entry: KevEntry) -> datetime:
        """Date entries by the release that added them, not midnight UTC."""
        released_at = self._released_at
        if released_at is not None:
            released_at = (
                released_at.replace(tzinfo=UTC)
                if released_at.tzinfo is None
                else released_at.astimezone(UTC)
            )
            if released_at.date() == entry.date_added:
                return released_at
        return datetime.combine(entry.date_added, time.min, tzinfo=UTC)
