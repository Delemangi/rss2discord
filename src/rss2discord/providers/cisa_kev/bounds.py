"""Source constants and safety limits for CISA's KEV catalog."""

from typing import Final

CISA_KEV_LABEL: Final = "CISA KEV"
CISA_KEV_URL: Final = "https://www.cisa.gov/sites/default/files/feeds/known_exploited_vulnerabilities.json"
CISA_KEV_DETAIL_URL: Final = "https://nvd.nist.gov/vuln/detail/{cve_id}"
# Only recent additions can be new; older entries need not be re-examined.
CISA_KEV_RECENT_ENTRIES: Final = 200
MAX_CISA_KEV_ENTRIES: Final = 20_000
MAX_CISA_KEV_RESPONSE_BYTES: Final = 32 * 1024 * 1024
MAX_CISA_KEV_SCAN_SECONDS: Final = 120.0
CISA_KEV_RANSOMWARE_COLOR: Final = 0xE02424
CISA_KEV_COLOR: Final = 0xFF8C00
