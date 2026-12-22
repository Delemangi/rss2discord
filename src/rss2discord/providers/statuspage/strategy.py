"""Outage announcements from Statuspage-hosted status pages."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import final, override

from rss2discord.models import EntryData, EntryId, SourceMetric
from rss2discord.providers.statuspage.bounds import (
    IMPACT_COLORS,
    MAX_LISTED_COMPONENTS,
    RESOLVED_COLOR,
    STATUSPAGE_LABEL,
)
from rss2discord.providers.statuspage.catalog import StatusPage, StatuspageClient
from rss2discord.providers.statuspage.models import Incident
from rss2discord.transports.base import ScraperStrategy


@dataclass(frozen=True, slots=True)
class IncidentEntry:
    incident: Incident
    link: str

    @property
    def occurred_at(self) -> datetime:
        return self.incident.ended_at or self.incident.created_at


@final
class StatuspageStrategy(ScraperStrategy):
    """Announce an incident once while it is open and once when it is resolved."""

    # A page without matching incidents is a complete first scan, so the first
    # outage after it is announced.
    seed_existing_on_first_fetch = True

    def __init__(
        self,
        is_shutdown_requested: Callable[[], bool] = lambda: False,
    ) -> None:
        self._is_shutdown_requested = is_shutdown_requested

    @override
    def fetch_entries(self, url: str) -> tuple[list[IncidentEntry], str]:
        page = StatusPage.from_url(url)
        incidents = StatuspageClient().fetch_incidents(
            page,
            self._is_shutdown_requested,
        )
        entries = [
            IncidentEntry(incident, f"{page.origin}/incidents/{incident.id}")
            for incident in incidents
        ]
        entries.sort(key=lambda entry: entry.occurred_at)
        return entries, STATUSPAGE_LABEL

    @override
    def get_entry_id(self, entry: IncidentEntry) -> EntryId:
        incident = entry.incident
        suffix = "" if incident.ended_at is None else ":resolved"
        return EntryId(f"{incident.id}{suffix}")

    @override
    def get_entry_data(self, entry: IncidentEntry) -> EntryData:
        incident = entry.incident
        resolved = incident.ended_at is not None
        metrics = (
            ("Impact", incident.impact.capitalize()),
            ("Affected", _component_names(incident)),
            ("Lasted", _duration(incident)),
        )
        body = next((update.body for update in incident.updates if update.body), "")
        return EntryData(
            title=f"Resolved: {incident.name}" if resolved else incident.name,
            link=entry.link,
            description=self._truncate(self._clean_html(body)),
            author="",
            timestamp=entry.occurred_at.isoformat(),
            source_metrics=tuple(
                SourceMetric(label, value) for label, value in metrics if value
            ),
            accent_color=(
                RESOLVED_COLOR if resolved else IMPACT_COLORS.get(incident.impact)
            ),
        )


def _component_names(incident: Incident) -> str:
    names = [component.name for component in incident.components]
    hidden = len(names) - MAX_LISTED_COMPONENTS
    listed = ", ".join(names[:MAX_LISTED_COMPONENTS])
    return f"{listed} and {hidden} more" if hidden > 0 else listed


def _duration(incident: Incident) -> str | None:
    """Format how long a resolved incident lasted, when the page recorded it."""
    if incident.ended_at is None:
        return None
    minutes = (incident.ended_at - incident.created_at) // timedelta(minutes=1)
    # Incidents published after the fact start and end at the same moment.
    if minutes < 1:
        return None
    hours, minutes = divmod(minutes, 60)
    days, hours = divmod(hours, 24)
    parts = ((days, "d"), (hours, "h"), (minutes, "min"))
    return " ".join(f"{value} {unit}" for value, unit in parts if value)
