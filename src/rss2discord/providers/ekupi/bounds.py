"""Safety limits and source constants for the eKupi HTML catalog."""

from typing import Final

EKUPI_LABEL: Final = "eKupi"
EKUPI_HOST: Final = "www.ekupi.mk"
EKUPI_ORIGIN: Final = f"https://{EKUPI_HOST}"
# Hosts accepted in configured URLs; the bare domain redirects to EKUPI_HOST.
EKUPI_ACCEPTED_HOSTS: Final = frozenset({EKUPI_HOST, "ekupi.mk"})
EKUPI_IMAGE_HOST: Final = "yekupi.blob.core.windows.net"
EKUPI_FEED_URL: Final = (
    f"{EKUPI_ORIGIN}/mk/%D0%BA%D0%BE%D0%BC%D0%BF%D1%98%D1%83%D1%82%D0%B5%D1%80%D0%B8"
    "/%D0%BB%D0%B0%D0%BF%D1%82%D0%BE%D0%BF%D0%B8-%D0%B8-%D0%BE%D0%BF%D1%80%D0%B5%D0%BC%D0%B0"
    "/c/10012"
)
EKUPI_USER_AGENT: Final = "rss2discord/0.1 (+https://github.com/Delemangi/rss2discord)"

# eKupi always lists 25 products per category page.
EKUPI_PAGE_SIZE: Final = 25
MAX_EKUPI_PAGES: Final = 200
MAX_EKUPI_PRODUCTS: Final = MAX_EKUPI_PAGES * EKUPI_PAGE_SIZE
MAX_EKUPI_RESPONSE_BYTES: Final = 5 * 1024 * 1024
MAX_EKUPI_SCAN_BYTES: Final = 1024 * 1024 * 1024
MAX_EKUPI_REQUESTS: Final = MAX_EKUPI_PAGES
MAX_EKUPI_SCAN_SECONDS: Final = 600.0
MAX_EKUPI_RETAINED_SNAPSHOTS: Final = 10_000
