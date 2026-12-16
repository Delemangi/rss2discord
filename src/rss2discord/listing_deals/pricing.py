"""Read a marketplace listing's asking price as whole denars."""

import re
from decimal import Decimal
from typing import Final

# The denar is pegged to the euro, so a fixed rate compares listings fairly.
MKD_PER_EUR: Final = Decimal("61.5")
# Prices at or below this are placeholders such as "1 €" or "5 €", never
# real asks for the electronics these feeds cover.
MIN_REAL_PRICE_MKD: Final = 500

# The amount must stand alone: "12.5 €" is a decimal this parser does not
# read, so it must not be mistaken for "5 €".
_PRICE: Final = re.compile(
    r"(?<![\d.,])(?P<amount>\d{1,3}(?:[ . ]\d{3})+|\d+)(?:,\d{1,2})?(?![\d.])\s*"
    r"(?P<currency>€|(?:eur|еур|евр[оа]?|ден|мкд|mkd|den)(?!\w))",
    re.IGNORECASE,
)
_SEPARATORS: Final = re.compile(r"[ . ]")
_EURO_TOKENS: Final = frozenset({"€", "eur", "еур", "евр", "евра", "евро"})


def parse_listing_price(text: str) -> int | None:
    """Return the price in denars, or ``None`` for missing or placeholder ones."""
    match = _PRICE.search(text)
    if match is None:
        return None
    amount = Decimal(_SEPARATORS.sub("", match.group("amount")))
    if match.group("currency").casefold() in _EURO_TOKENS:
        amount *= MKD_PER_EUR
    denars = int(amount)
    return denars if denars > MIN_REAL_PRICE_MKD else None
