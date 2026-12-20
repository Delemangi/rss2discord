"""One RiverSoft listing card."""

from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal


@dataclass(frozen=True, slots=True)
class RiverSoftProduct:
    product_id: str
    name: str
    url: str
    image_url: str | None
    price: Decimal
    original_price: Decimal | None
    available: bool | None
    observed_at: datetime
