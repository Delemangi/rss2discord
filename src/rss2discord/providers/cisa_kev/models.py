"""Validated entries of CISA's Known Exploited Vulnerabilities catalog."""

from __future__ import annotations

from datetime import date, datetime

from pydantic import BaseModel, ConfigDict, Field


class KevEntry(BaseModel):
    model_config = ConfigDict(extra="ignore", frozen=True, populate_by_name=True)

    cve_id: str = Field(alias="cveID", pattern=r"^CVE-\d{4}-\d{4,9}$")
    vendor: str = Field(alias="vendorProject", min_length=1, max_length=200)
    product: str = Field(min_length=1, max_length=200)
    name: str = Field(alias="vulnerabilityName", min_length=1, max_length=500)
    date_added: date = Field(alias="dateAdded")
    description: str = Field(default="", alias="shortDescription", max_length=4000)
    due_date: date | None = Field(default=None, alias="dueDate")
    ransomware: str = Field(default="Unknown", alias="knownRansomwareCampaignUse")


class KevCatalog(BaseModel):
    model_config = ConfigDict(extra="ignore", frozen=True, populate_by_name=True)

    released_at: datetime = Field(alias="dateReleased")
    entries: tuple[KevEntry, ...]
