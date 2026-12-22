"""Source constants and safety limits for the Awesome-Selfhosted list."""

from typing import Final

AWESOME_SELFHOSTED_LABEL: Final = "Awesome-Selfhosted"
AWESOME_SELFHOSTED_URL: Final = (
    "https://raw.githubusercontent.com/awesome-selfhosted/awesome-selfhosted"
    "/master/README.md"
)
MAX_AWESOME_SELFHOSTED_RESPONSE_BYTES: Final = 8 * 1024 * 1024
MAX_AWESOME_SELFHOSTED_SCAN_SECONDS: Final = 60.0
# One in this many entries may be malformed before the list format is suspect.
MALFORMED_ENTRY_SHARE: Final = 10
