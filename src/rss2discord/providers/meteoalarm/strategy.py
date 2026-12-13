"""MeteoAlarm weather warning strategy."""

from datetime import datetime
from typing import final, override

from rss2discord.models import EntryData, EntryId, SourceMetric
from rss2discord.providers.meteoalarm.bounds import (
    METEOALARM_FALLBACK_LINK,
    METEOALARM_LABEL,
)
from rss2discord.providers.meteoalarm.catalog import MeteoAlarmCatalogClient
from rss2discord.providers.meteoalarm.models import WeatherWarning
from rss2discord.transports.base import ScraperStrategy
from rss2discord.url_normalization import normalize_http_url

MESSAGE_PREFIXES = {"update": "Updated: ", "cancel": "Cancelled: "}


@final
class MeteoAlarmStrategy(ScraperStrategy):
    """Discover active warnings from a MeteoAlarm country warnings feed."""

    seed_existing_on_first_fetch = True

    def __init__(self) -> None:
        self._client = MeteoAlarmCatalogClient()

    @override
    def fetch_entries(self, url: str) -> tuple[list[WeatherWarning], str]:
        return list(self._client.fetch_warnings(url)), METEOALARM_LABEL

    @override
    def get_entry_id(self, entry: WeatherWarning) -> EntryId:
        return EntryId(entry.identifier)

    @override
    def get_entry_data(self, entry: WeatherWarning) -> EntryData:
        description = "\n\n".join(
            part for part in (entry.description, entry.instruction) if part
        )
        metrics: list[SourceMetric] = []
        if entry.severity:
            metrics.append(SourceMetric("Severity", entry.severity))
        if entry.onset:
            metrics.append(SourceMetric("From", _discord_time(entry.onset)))
        if entry.expires:
            metrics.append(SourceMetric("Until", _discord_time(entry.expires)))
        link = (
            normalize_http_url(entry.web) if entry.web else None
        ) or METEOALARM_FALLBACK_LINK
        return EntryData(
            title=_title(entry),
            link=link,
            description=self._truncate(description),
            author=entry.sender_name,
            timestamp=entry.sent,
            categories=("weather",),
            source_metrics=tuple(metrics),
        )


def _title(entry: WeatherWarning) -> str:
    prefix = MESSAGE_PREFIXES.get(entry.message_type.casefold(), "")
    level = f"{entry.awareness_level} " if entry.awareness_level else ""
    subject = entry.event or entry.headline or "Weather"
    areas = ", ".join(entry.areas)
    title = f"{prefix}{level}{subject} warning"
    return f"{title} — {areas}" if areas else title


def _discord_time(value: str) -> str:
    return f"<t:{int(datetime.fromisoformat(value).timestamp())}:f>"
