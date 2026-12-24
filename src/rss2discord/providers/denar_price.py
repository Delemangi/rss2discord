"""Parse comma-grouped denar prices such as "20,999.00 ден"."""

import re
from decimal import Decimal, InvalidOperation
from html import unescape
from typing import Final

from rss2discord.price_amount import (
    PriceAmountValidationError,
    canonicalize_price_amount,
)

_AMOUNT_RE: Final = re.compile(
    r"(?<!\d)((?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d{1,2})?)(?!\d)",
)
_CURRENCY_SUFFIX_RE: Final = re.compile(r"\s*(?:ден\.?|MKD\.?)\s*$", re.IGNORECASE)


def parse_comma_grouped_mkd(value: str) -> Decimal | None:
    """Parse one bounded Macedonian denar display amount, or return ``None``."""
    text = " ".join(unescape(value).replace("\xa0", " ").split())
    text = _CURRENCY_SUFFIX_RE.sub("", text).strip()
    match = _AMOUNT_RE.fullmatch(text)
    if match is None:
        return None
    normalized = match.group(1).replace(",", "")
    try:
        amount = Decimal(normalized)
        canonicalize_price_amount(amount)
    except InvalidOperation, PriceAmountValidationError:
        return None
    return amount if amount > 0 else None
