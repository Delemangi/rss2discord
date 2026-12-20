"""Source constants and safety limits for the RiverSoft shop."""

from typing import Final

RIVERSOFT_LABEL: Final = "RiverSoft"
RIVERSOFT_HOST: Final = "riversoft.mk"
RIVERSOFT_ORIGIN: Final = f"https://{RIVERSOFT_HOST}"
# Discovery reads the newest products; price scans use a stable name order
# so the listing does not reshuffle between pages during a scan.
RIVERSOFT_NEWEST_SORT: Final = "new"
RIVERSOFT_STABLE_SORT: Final = "name"
RIVERSOFT_IN_STOCK: Final = "На залиха"

RIVERSOFT_PAGE_SIZE: Final = 60
MAX_RIVERSOFT_PAGES: Final = 200
MAX_RIVERSOFT_PRODUCTS: Final = MAX_RIVERSOFT_PAGES * RIVERSOFT_PAGE_SIZE
MAX_RIVERSOFT_RESPONSE_BYTES: Final = 8 * 1024 * 1024
MAX_RIVERSOFT_SCAN_BYTES: Final = 1024 * 1024 * 1024
MAX_RIVERSOFT_SCAN_SECONDS: Final = 900.0
RIVERSOFT_PAGE_DELAY_SECONDS: Final = 2.0
