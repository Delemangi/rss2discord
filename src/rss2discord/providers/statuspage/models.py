"""Incidents published by the Statuspage API."""

from __future__ import annotations

from typing import Final

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field

from rss2discord.providers.statuspage.bounds import IMPACT_RANKS
from rss2discord.providers.tolerant_items import TolerantItems

_RESOLVED_STATUSES: Final = frozenset({"resolved", "postmortem"})


class IncidentUpdate(BaseModel):
    model_config = ConfigDict(extra="ignore", frozen=True)

    body: str | None = None


class IncidentComponent(BaseModel):
    model_config = ConfigDict(extra="ignore", frozen=True)

    name: str


class Incident(BaseModel):
    model_config = ConfigDict(extra="ignore", frozen=True)

    id: str = Field(pattern=r"^[A-Za-z0-9]{1,64}$")
    name: str = Field(min_length=1, max_length=1000)
    status: str
    impact: str
    created_at: AwareDatetime
    updated_at: AwareDatetime
    resolved_at: AwareDatetime | None = None
    # Newest first.
    updates: tuple[IncidentUpdate, ...] = Field(default=(), alias="incident_updates")
    components: tuple[IncidentComponent, ...] = ()

    @property
    def impact_rank(self) -> int:
        return IMPACT_RANKS.get(self.impact, 0)

    @property
    def ended_at(self) -> AwareDatetime | None:
        if self.resolved_at is not None:
            return self.resolved_at
        return self.updated_at if self.status in _RESOLVED_STATUSES else None


class IncidentHistory(BaseModel):
    model_config = ConfigDict(extra="ignore", frozen=True)

    incidents: TolerantItems[Incident]
