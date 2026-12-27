"""Source constants and safety limits for the Laptop.mk shop."""

from typing import Final

LAPTOP_MK_LABEL: Final = "Laptop.mk"
LAPTOP_MK_HOST: Final = "laptop.mk"
# Laptop.mk's sister shop runs the same storefront.
COMPUTER_MK_LABEL: Final = "Computer.mk"
COMPUTER_MK_HOST: Final = "computer.mk"
LAPTOP_MK_HOSTS: Final = frozenset({LAPTOP_MK_HOST, COMPUTER_MK_HOST})
COMPUTER_MK_PAGE_DELAY_SECONDS: Final = 2.0
MAX_COMPUTER_MK_PAGES: Final = 40
# OpenCart sort keys: newest first for discovery, by name for price scans.
LAPTOP_MK_NEWEST_SORT: Final = ("p.date_added", "DESC")
LAPTOP_MK_STABLE_SORT: Final = ("pd.name", "ASC")
LAPTOP_MK_DISCOVERY_LIMIT: Final = 100
# OpenCart honours a large page size, so a whole category is one request.
MAX_LAPTOP_MK_PRODUCTS: Final = 1000
MAX_LAPTOP_MK_RESPONSE_BYTES: Final = 16 * 1024 * 1024
MAX_LAPTOP_MK_SCAN_BYTES: Final = 64 * 1024 * 1024
MAX_LAPTOP_MK_SCAN_SECONDS: Final = 300.0
LAPTOP_MK_RESPONSE_SECONDS: Final = 60.0
