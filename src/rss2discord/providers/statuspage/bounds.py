"""Source constants and safety limits for Statuspage incident histories."""

from typing import Final

STATUSPAGE_LABEL: Final = "Statuspage"
STATUSPAGE_INCIDENTS_PATH: Final = "/api/v2/incidents.json"
IMPACT_PARAMETER: Final = "impact"
IMPACT_RANKS: Final = {"none": 0, "minor": 1, "major": 2, "critical": 3}
DEFAULT_MINIMUM_IMPACT: Final = "major"
IMPACT_COLORS: Final = {
    "none": 0x6B7280,
    "minor": 0xF2C94C,
    "major": 0xFF8C00,
    "critical": 0xE02424,
}
RESOLVED_COLOR: Final = 0x3BA55D
MAX_LISTED_COMPONENTS: Final = 5
MAX_STATUSPAGE_RESPONSE_BYTES: Final = 8 * 1024 * 1024
MAX_STATUSPAGE_SCAN_SECONDS: Final = 60.0
