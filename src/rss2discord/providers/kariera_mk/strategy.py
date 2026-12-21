"""Kariera.mk job discovery."""

from collections.abc import Callable
from datetime import UTC, datetime, time
from typing import final, override

from rss2discord.models import EntryData, EntryId
from rss2discord.providers.job_cards import job_metrics, salary_text
from rss2discord.providers.kariera_mk.bounds import (
    KARIERA_MK_COLOR,
    KARIERA_MK_LABEL,
    KARIERA_MK_STATE_COLOR,
)
from rss2discord.providers.kariera_mk.catalog import KarieraMkClient
from rss2discord.providers.kariera_mk.models import KarieraJob
from rss2discord.transports.base import ScraperStrategy

PUBLIC_SECTOR_KIND = "public-sector"


@final
class KarieraMkStrategy(ScraperStrategy):
    """Announce new jobs from one Kariera.mk API query."""

    seed_existing_on_first_fetch = True

    def __init__(
        self,
        is_shutdown_requested: Callable[[], bool] = lambda: False,
    ) -> None:
        self._is_shutdown_requested = is_shutdown_requested

    @override
    def fetch_entries(self, url: str) -> tuple[list[KarieraJob], str]:
        jobs = KarieraMkClient().fetch_jobs(url, self._is_shutdown_requested)
        jobs.sort(key=lambda job: (job.date_posted, job.id))
        return jobs, KARIERA_MK_LABEL

    @override
    def get_entry_id(self, entry: KarieraJob) -> EntryId:
        return EntryId(entry.id)

    @override
    def get_entry_data(self, entry: KarieraJob) -> EntryData:
        public_sector = entry.kind == PUBLIC_SECTOR_KIND
        salary = entry.salary
        return EntryData(
            title=entry.title,
            link=entry.url,
            description="",
            author="",
            timestamp=datetime.combine(entry.date_posted, time.min, UTC).isoformat(),
            source_metrics=job_metrics(
                company=entry.company,
                location=entry.location.label if entry.location else None,
                role=entry.occupation.label if entry.occupation else None,
                salary=(
                    salary_text(salary.min, salary.max, salary.currency)
                    if salary is not None
                    else None
                ),
                deadline=entry.valid_through,
            ),
            accent_color=KARIERA_MK_STATE_COLOR if public_sector else KARIERA_MK_COLOR,
        )
