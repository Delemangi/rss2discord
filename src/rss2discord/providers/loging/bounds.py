"""Source constants and safety limits for the Loging electronics shop."""

from typing import Final

LOGING_LABEL: Final = "Loging"
LOGING_HOST: Final = "www.loging.mk"
LOGING_ORIGIN: Final = f"https://{LOGING_HOST}"
# Discovery reads the newest products; price scans use a stable title order.
LOGING_NEWEST_SORT: Final = ("date", "desc")
LOGING_STABLE_SORT: Final = ("title", "asc")
LOGING_IN_STOCK: Final = "in-stock"
LOGING_EXPECTED: Final = "expected"

# The storefront serves a fixed 12 products per server-rendered page.
MAX_LOGING_PAGE_SIZE: Final = 100
MAX_LOGING_PAGES: Final = 250
MAX_LOGING_PRODUCTS: Final = 3000
MAX_LOGING_RESPONSE_BYTES: Final = 4 * 1024 * 1024
MAX_LOGING_SCAN_BYTES: Final = 512 * 1024 * 1024
MAX_LOGING_SCAN_SECONDS: Final = 1200.0
LOGING_PAGE_DELAY_SECONDS: Final = 2.0
