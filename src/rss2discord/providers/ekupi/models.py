"""Normalized models extracted from eKupi category listing HTML."""

from dataclasses import dataclass, field
from datetime import UTC, datetime
from decimal import Decimal
from functools import partial


@dataclass(frozen=True, slots=True)
class EkupiProduct:
    product_id: str
    name: str
    url: str
    image_url: str | None
    brand: str | None
    price: Decimal
    original_price: Decimal | None
    observed_at: datetime = field(default_factory=partial(datetime.now, UTC))
