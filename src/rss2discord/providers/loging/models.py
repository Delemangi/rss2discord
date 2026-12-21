"""Loging listing data embedded in its server-rendered category pages."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal

from pydantic import BaseModel, ConfigDict, Field

from rss2discord.providers.tolerant_items import TolerantItems


class RawLogingProduct(BaseModel):
    model_config = ConfigDict(extra="ignore", frozen=True, populate_by_name=True)

    id: int = Field(gt=0)
    title: str = Field(min_length=1, max_length=500)
    code: str | None = Field(default=None, max_length=200)
    url: str = Field(min_length=1, max_length=1000)
    image_url: str | None = Field(default=None, alias="imageUrl", max_length=1000)
    price: Decimal | None = None
    is_for_sale: bool = Field(default=True, alias="isForSale")
    stock: str | None = Field(default=None, max_length=64)


class RawLogingCategory(BaseModel):
    model_config = ConfigDict(extra="ignore", frozen=True)

    id: int


class RawLogingListing(BaseModel):
    model_config = ConfigDict(extra="ignore", frozen=True)

    products: TolerantItems[RawLogingProduct] = Field(max_length=100)
    total: int = Field(ge=0)
    page: int = Field(ge=1)
    size: int = Field(ge=1)
    sort: str
    dir: str
    category: RawLogingCategory | None = None


@dataclass(frozen=True, slots=True)
class LogingProduct:
    product_id: str
    name: str
    url: str
    image_url: str | None
    price: Decimal
    available: bool | None
    sku: str | None
    observed_at: datetime
