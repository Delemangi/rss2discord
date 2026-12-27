"""One written style for the prices different sources format in their own way."""

import re
from decimal import Decimal
from typing import Final

UNSTATED_PRICE: Final = "Not stated"
# Sellers enter 0 or 1 when a form demands a price they do not want to give.
MAX_PLACEHOLDER_PRICE: Final = 1

_PRICE: Final = re.compile(
    r"(?<![\w.,])"
    r"(?P<whole>[1-9]\d{0,2}(?:[ \u00a0.,]\d{3})+|\d+)"
    r"(?:[.,](?P<fraction>\d{1,2}))?"
    r"\s*(?P<currency>ден\.?|МКД\.?|MKD\.?|ЕУР|EUR|€)(?!\w)"
    r"(?:\s*/\s*(?:(?P<period>месечно|дневно)(?!\S)|$))?",
    re.IGNORECASE,
)
_NOT_DIGITS: Final = re.compile(r"\D")
_EURO_NAMES: Final = frozenset({"еур", "eur", "€"})
_PERIODS: Final = {"месечно": " / month", "дневно": " / day"}


def tidy_prices(text: str) -> str:
    """Write every denar and euro amount as ``15.991 ден.`` or ``12,50 €``."""
    return _PRICE.sub(_tidy_price, text)


def is_placeholder_price(text: str) -> bool:
    """Report whether a price only fills a mandatory field."""
    match = _PRICE.fullmatch(text.strip())
    if match is None:
        return False
    whole = _NOT_DIGITS.sub("", match["whole"])
    return Decimal(f"{whole}.{match['fraction'] or 0}") <= MAX_PLACEHOLDER_PRICE


def _tidy_price(match: re.Match[str]) -> str:
    whole = f"{int(_NOT_DIGITS.sub('', match['whole'])):,}".replace(",", ".")
    fraction = match["fraction"]
    amount = f"{whole},{fraction}" if fraction and int(fraction) else whole
    currency = "€" if match["currency"].casefold() in _EURO_NAMES else "ден."
    period = _PERIODS.get((match["period"] or "").casefold(), "")
    return f"{amount} {currency}{period}"
