"""Validated jobs from Kariera.mk's public API."""

from __future__ import annotations

from datetime import date

from pydantic import BaseModel, ConfigDict, Field, field_validator


class KarieraNamed(BaseModel):
    model_config = ConfigDict(extra="ignore", frozen=True, populate_by_name=True)

    name: str | None = Field(default=None, max_length=300)
    name_en: str | None = Field(default=None, alias="nameEn", max_length=300)

    @property
    def label(self) -> str | None:
        return self.name or self.name_en or None


class KarieraSalary(BaseModel):
    model_config = ConfigDict(extra="ignore", frozen=True)

    min: int | None = Field(default=None, ge=0)
    max: int | None = Field(default=None, ge=0)
    currency: str | None = Field(default=None, max_length=10)


class KarieraJob(BaseModel):
    """One job; private and public-sector jobs share this shape."""

    model_config = ConfigDict(extra="ignore", frozen=True, populate_by_name=True)

    id: str = Field(pattern=r"^[A-Za-z0-9_-]{1,64}$")
    title: str = Field(min_length=1, max_length=1000)
    url: str = Field(pattern=r"^https://kariera\.mk/")
    kind: str | None = Field(default=None, max_length=50)
    date_posted: date = Field(alias="datePosted")
    valid_through: date | None = Field(default=None, alias="validThrough")
    occupation: KarieraNamed | None = None
    location: KarieraNamed | None = None
    company: str | None = Field(default=None, max_length=300)
    salary: KarieraSalary | None = None

    @field_validator("company", mode="before")
    @classmethod
    def company_name(cls, value: object) -> object:
        # Private jobs carry a company object; public-sector jobs a plain name.
        if isinstance(value, dict):
            return value.get("name") or None
        return value or None


class KarieraPage(BaseModel):
    model_config = ConfigDict(extra="ignore", frozen=True, populate_by_name=True)

    has_more: bool = Field(alias="hasMore")
    items: list[object]
