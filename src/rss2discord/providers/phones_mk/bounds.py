"""Source constants and safety limits for the Phones.mk price aggregator."""

from typing import Final

PHONES_MK_LABEL: Final = "Phones.mk"
PHONES_MK_HOST: Final = "phones.mk"
PHONES_MK_ORIGIN: Final = f"https://{PHONES_MK_HOST}"
PHONES_MK_IMAGE_HOST: Final = "phones-mk-images.s3.eu-central-1.amazonaws.com"
# The default listing is phones; other device types are separate listings.
PHONES_MK_DEVICE_TYPES: Final = frozenset({"tablets", "smartwatches", "earphones"})
PHONES_MK_NEWEST_SORT: Final = "najnovo"

PHONES_MK_PAGE_SIZE: Final = 12
# Discovery reads the newest models; new models arrive a few at a time.
PHONES_MK_DISCOVERY_PAGES: Final = 2
MAX_PHONES_MK_PAGES: Final = 100
MAX_PHONES_MK_RESPONSE_BYTES: Final = 4 * 1024 * 1024
MAX_PHONES_MK_SCAN_BYTES: Final = 256 * 1024 * 1024
MAX_PHONES_MK_SCAN_SECONDS: Final = 600.0
PHONES_MK_PAGE_DELAY_SECONDS: Final = 2.0
MAX_PHONES_MK_RETAINED_SNAPSHOTS: Final = MAX_PHONES_MK_PAGES * PHONES_MK_PAGE_SIZE
