"""One Phones.mk device model with its lowest offer across shops."""

from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal


@dataclass(frozen=True, slots=True)
class PhonesMkModel:
    model_id: str
    name: str
    url: str
    image_url: str | None
    price: Decimal
    offers: int
    observed_at: datetime
