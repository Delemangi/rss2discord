"""Source constants and safety limits for the Insomnia shop."""

from typing import Final

INSOMNIA_LABEL: Final = "Insomnia"
INSOMNIA_HOST: Final = "insomnia.mk"
MAX_INSOMNIA_PRODUCTS: Final = 1000
# A product card takes about 5 KB, so a full category stays well below this.
MAX_INSOMNIA_RESPONSE_BYTES: Final = 16 * 1024 * 1024
MAX_INSOMNIA_SCAN_SECONDS: Final = 180.0
INSOMNIA_RESPONSE_SECONDS: Final = 60.0
