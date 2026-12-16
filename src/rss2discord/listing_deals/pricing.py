"""Read a marketplace listing's asking price as whole denars."""

import re
from decimal import Decimal
from typing import Final

# The denar is pegged to the euro, so a fixed rate compares listings fairly.
MKD_PER_EUR: Final = Decimal("61.5")
# Prices at or below this are placeholders such as "1 €" or "5 €", never
# real asks for the electronics these feeds cover.
MIN_REAL_PRICE_MKD: Final = 500

_PRICE: Final = re.compile(
    r"(?P<amount>\d{1,3}(?:[ . ]\d{3})+|\d+)(?:,\d{1,2})?\s*"
    r"(?P<currency>€|eur|еур|евр[оа]?|ден\.?|мкд|mkd|den\.?)",
    re.IGNORECASE,
)
_EURO_TOKENS: Final = frozenset({"€", "eur", "еур", "евр", "евра", "евро"})


def parse_listing_price(text: str) -> int | None:
    """Return the price in denars, or ``None`` for missing or placeholder ones."""
    match = _PRICE.search(text)
    if match is None:
        return None
    amount = Decimal(re.sub(r"[ . ]", "", match.group("amount")))
    currency = match.group("currency").casefold().rstrip(".")
    if currency in _EURO_TOKENS:
        amount *= MKD_PER_EUR
    denars = int(amount)
    return denars if denars > MIN_REAL_PRICE_MKD else None
