"""Shared application defaults."""

from typing import Final

DEFAULT_PRICE_INLINE_LIMIT: Final = 100
PRICE_HISTORY_WINDOW_DAYS: Final = 30
# Raw observations back the finite windows; older rows are pruned while the
# per-product extremes table keeps all-time comparisons available.
PRICE_HISTORY_RETENTION_DAYS: Final = 730
# Classified listings back typical prices for this long.
LISTING_HISTORY_RETENTION_DAYS: Final = 180
# A deal is judged against the typical price over this window.
USUAL_PRICE_WINDOW_DAYS: Final = 90
# Restock context counts transitions inside this recent window.
RESTOCK_HISTORY_WINDOW_DAYS: Final = 90
# Ordered from shortest to longest; ``None`` means the product's full history.
PRICE_HISTORY_WINDOWS: Final = (
    (30, "30-day"),
    (90, "90-day"),
    (180, "6-month"),
    (365, "1-year"),
    (None, "all-time"),
)
# Sent price notifications are only a delivery record, and bulk price changes
# create thousands of them a day.
SENT_NOTIFICATION_RETENTION_DAYS: Final = 30
