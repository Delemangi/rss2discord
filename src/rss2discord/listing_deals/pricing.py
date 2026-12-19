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
    r"(?P<currency>€|(?:eur|еур|евр[оа]?|ден(?:ари|ар)?|мкд|mkd|den(?:ari)?)(?!\w))",
    re.IGNORECASE,
)
_SEPARATORS: Final = re.compile(r"[ . ]")
_EURO_TOKENS: Final = frozenset({"€", "eur", "еур", "евр", "евра", "евро"})
# A denar price in the text replaces a euro one only when it is about the
# same number, the sign of a denar amount typed into the euro field; a
# smaller one, such as a delivery fee or an accessory, does not.
_SAME_NUMBER_MIN_RATIO: Final = Decimal(2) / 3
_SAME_NUMBER_MAX_RATIO: Final = Decimal("1.5")


def parse_listing_price(price: str, description: str = "") -> int | None:
    """Return the price in denars, or ``None`` for missing or placeholder ones.

    Sellers often pick the euro field for an amount they mean in denars, then
    state the denar price in the text ("6.000 €" beside "Цена: 6.000 денари").
    Reading that as euros inflates the price 61.5 times, so a denar price in
    the description of about the same number wins over the euro field.
    """
    match = _PRICE.search(price)
    if match is None:
        return None
    denars = _denars(match)
    if _is_euro(match):
        number = _number(match)
        stated = next(
            (
                found
                for found in _PRICE.finditer(description)
                if not _is_euro(found)
                and number * _SAME_NUMBER_MIN_RATIO
                <= _number(found)
                <= number * _SAME_NUMBER_MAX_RATIO
            ),
            None,
        )
        if stated is not None:
            denars = _denars(stated)
    return denars if denars > MIN_REAL_PRICE_MKD else None


def _is_euro(match: re.Match[str]) -> bool:
    return match.group("currency").casefold() in _EURO_TOKENS


def _number(match: re.Match[str]) -> Decimal:
    return Decimal(_SEPARATORS.sub("", match.group("amount")))


def _denars(match: re.Match[str]) -> int:
    amount = _number(match)
    if _is_euro(match):
        amount *= MKD_PER_EUR
    return int(amount)
