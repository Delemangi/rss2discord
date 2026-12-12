"""Immutable request and response limits for the Arctic Shift archive."""

from typing import Final

ARCTIC_SHIFT_LABEL: Final = "Arctic Shift"
ARCTIC_SHIFT_ORIGIN: Final = "https://arctic-shift.photon-reddit.com"
ARCTIC_SHIFT_SEARCH_PATH: Final = "/api/posts/search"
ARCTIC_SHIFT_PAGE_SIZE: Final = 100
ARCTIC_SHIFT_REQUEST_SECONDS: Final = 30.0
MAX_ARCTIC_SHIFT_RESPONSE_BYTES: Final = 8 * 1024 * 1024
ARCTIC_SHIFT_STREAM_CHUNK_BYTES: Final = 64 * 1024
# Arctic Shift returns 422 for server-side timeouts/load. Back off long enough
# for the archive to recover instead of immediately repeating the query.
ARCTIC_SHIFT_RATE_LIMIT_BACKOFF_SECONDS: Final = 60.0
# The archive rejects a share of requests with a fast 422 regardless of query
# shape, and a retry seconds later usually succeeds. Retry the same page with
# these delays so one rejected page does not restart the whole listing scan.
ARCTIC_SHIFT_PAGE_RETRY_DELAYS_SECONDS: Final = (5.0, 10.0, 20.0)
ARCTIC_SHIFT_USER_AGENT: Final = (
    "rss2discord/0.1 (+https://github.com/Delemangi/rss2discord)"
)
