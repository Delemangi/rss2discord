"""Validated jobs from Vrabotuvanje.com.mk's search API."""

from __future__ import annotations

from datetime import datetime

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, field_validator


class VrabotuvanjeOrganization(BaseModel):
    model_config = ConfigDict(extra="ignore", frozen=True, populate_by_name=True)

    name: str = Field(min_length=1, max_length=300)
    logo_url: str | None = Field(default=None, alias="logoUrl", max_length=2048)


class VrabotuvanjeSalary(BaseModel):
    model_config = ConfigDict(extra="ignore", frozen=True, populate_by_name=True)

    minimum: int | None = Field(default=None, alias="from", ge=0)
    maximum: int | None = Field(default=None, alias="to", ge=0)
    currency: str | None = Field(default=None, max_length=10)


class VrabotuvanjeJob(BaseModel):
    model_config = ConfigDict(extra="ignore", frozen=True, populate_by_name=True)

    id: str = Field(
        pattern=r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$",
    )
    title: str = Field(min_length=1, max_length=1000)
    slug: str = Field(pattern=r"^[A-Za-z0-9-]{0,1000}$")
    published_at: AwareDatetime = Field(alias="publishedAt")
    ends_at: datetime | None = Field(default=None, alias="endsAt")
    location: str | None = Field(default=None, max_length=500)
    organization: VrabotuvanjeOrganization | None = None
    salary: VrabotuvanjeSalary | None = None

    @field_validator("organization", mode="before")
    @classmethod
    def anonymous_employer(cls, value: object) -> object:
        # Anonymous ads name the employer with the string "incognito".
        return value if isinstance(value, dict) else None


class VrabotuvanjeGroup(BaseModel):
    model_config = ConfigDict(extra="ignore", frozen=True)

    jobs: list[object]


class VrabotuvanjePage(BaseModel):
    model_config = ConfigDict(extra="ignore", frozen=True, populate_by_name=True)

    total_pages: int = Field(alias="totalPages", ge=0)
    items: list[VrabotuvanjeGroup]
