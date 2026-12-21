"""Source constants and safety limits for Vrabotuvanje.com.mk."""

from typing import Final

VRABOTUVANJE_LABEL: Final = "Vrabotuvanje.com.mk"
VRABOTUVANJE_HOST: Final = "www.vrabotuvanje.com.mk"
VRABOTUVANJE_LISTING_PATH: Final = "/rabotni-mesta"
VRABOTUVANJE_SEARCH_URL: Final = "https://www.vrabotuvanje.com.mk/api/proxy/jobs/search"
VRABOTUVANJE_JOB_URL: Final = "https://www.vrabotuvanje.com.mk/rabota/{id}/{slug}"
# The shared proxy serves several countries; this header selects Macedonia.
VRABOTUVANJE_TENANT_HEADER: Final = ("x-app", "vrabotuvanje.com.mk")
# Search pages hold up to this many job groups, each with one or more jobs.
VRABOTUVANJE_PAGE_SIZE: Final = 50
MAX_VRABOTUVANJE_PAGES: Final = 20
MAX_VRABOTUVANJE_RESPONSE_BYTES: Final = 8 * 1024 * 1024
MAX_VRABOTUVANJE_SCAN_BYTES: Final = 64 * 1024 * 1024
MAX_VRABOTUVANJE_SCAN_SECONDS: Final = 180.0
VRABOTUVANJE_PAGE_DELAY_SECONDS: Final = 1.0
VRABOTUVANJE_COLOR: Final = 0x00A19A
