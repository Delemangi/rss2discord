"""One Insomnia listing card."""

from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal


@dataclass(frozen=True, slots=True)
class InsomniaProduct:
    product_id: str
    name: str
    url: str
    image_url: str | None
    price: Decimal
    original_price: Decimal | None
    stock: str
    available: bool
    # The parts or properties the card lists, one per line.
    specifications: str
    observed_at: datetime
