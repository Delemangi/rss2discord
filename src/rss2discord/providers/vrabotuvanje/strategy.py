"""Vrabotuvanje.com.mk job discovery."""

from collections.abc import Callable
from typing import final, override

from rss2discord.models import EntryData, EntryId
from rss2discord.providers.job_cards import job_metrics, salary_text
from rss2discord.providers.vrabotuvanje.bounds import (
    VRABOTUVANJE_COLOR,
    VRABOTUVANJE_JOB_URL,
    VRABOTUVANJE_LABEL,
)
from rss2discord.providers.vrabotuvanje.catalog import VrabotuvanjeClient
from rss2discord.providers.vrabotuvanje.models import VrabotuvanjeJob
from rss2discord.transports.base import ScraperStrategy
from rss2discord.url_normalization import normalize_remote_media_url


@final
class VrabotuvanjeStrategy(ScraperStrategy):
    """Announce new jobs from one Vrabotuvanje.com.mk search."""

    seed_existing_on_first_fetch = True

    def __init__(
        self,
        is_shutdown_requested: Callable[[], bool] = lambda: False,
    ) -> None:
        self._is_shutdown_requested = is_shutdown_requested

    @override
    def fetch_entries(self, url: str) -> tuple[list[VrabotuvanjeJob], str]:
        jobs = VrabotuvanjeClient().fetch_jobs(url, self._is_shutdown_requested)
        jobs.sort(key=lambda job: (job.published_at, job.id))
        return jobs, VRABOTUVANJE_LABEL

    @override
    def get_entry_id(self, entry: VrabotuvanjeJob) -> EntryId:
        return EntryId(entry.id)

    @override
    def get_entry_data(self, entry: VrabotuvanjeJob) -> EntryData:
        organization = entry.organization
        salary = entry.salary
        logo = organization.logo_url if organization is not None else None
        return EntryData(
            title=entry.title,
            link=VRABOTUVANJE_JOB_URL.format(id=entry.id, slug=entry.slug),
            description="",
            author="",
            timestamp=entry.published_at.isoformat(),
            image_url=normalize_remote_media_url(logo) if logo else None,
            source_metrics=job_metrics(
                company=organization.name if organization is not None else None,
                location=entry.location,
                salary=(
                    salary_text(salary.minimum, salary.maximum, salary.currency)
                    if salary is not None
                    else None
                ),
                deadline=entry.ends_at.date() if entry.ends_at is not None else None,
            ),
            accent_color=VRABOTUVANJE_COLOR,
        )
