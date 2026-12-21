"""One Laptop.mk listing card."""

from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal


@dataclass(frozen=True, slots=True)
class LaptopMkProduct:
    product_id: str
    name: str
    url: str
    image_url: str | None
    price: Decimal
    original_price: Decimal | None
    available: bool
    brand: str | None
    sku: str | None
    observed_at: datetime
