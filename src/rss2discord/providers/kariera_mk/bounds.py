"""Source constants and safety limits for Kariera.mk's public jobs API."""

from typing import Final

KARIERA_MK_LABEL: Final = "Kariera.mk"
KARIERA_MK_HOST: Final = "kariera.mk"
KARIERA_MK_JOBS_PATH: Final = "/api/v1/jobs"
KARIERA_MK_STATE_JOBS_PATH: Final = "/api/v1/state-jobs"
KARIERA_MK_PATHS: Final = frozenset({KARIERA_MK_JOBS_PATH, KARIERA_MK_STATE_JOBS_PATH})
# The API caps one page at 50 jobs; every active job fits in a few pages.
KARIERA_MK_PAGE_SIZE: Final = 50
MAX_KARIERA_MK_PAGES: Final = 20
MAX_KARIERA_MK_RESPONSE_BYTES: Final = 4 * 1024 * 1024
MAX_KARIERA_MK_SCAN_BYTES: Final = 32 * 1024 * 1024
MAX_KARIERA_MK_SCAN_SECONDS: Final = 180.0
KARIERA_MK_PAGE_DELAY_SECONDS: Final = 1.0
KARIERA_MK_COLOR: Final = 0x1E88E5
KARIERA_MK_STATE_COLOR: Final = 0x6D4C41
