"""Source constants and safety limits for GitHub repository advisories."""

from typing import Final

GITHUB_ADVISORIES_LABEL: Final = "GitHub Advisories"
SEVERITY_PARAMETER: Final = "min_severity"
SEVERITY_RANKS: Final = {"low": 0, "medium": 1, "high": 2, "critical": 3}
DEFAULT_MINIMUM_SEVERITY: Final = "high"
SEVERITY_COLORS: Final = {
    "low": 0x6B7280,
    "medium": 0xF2C94C,
    "high": 0xFF8C00,
    "critical": 0xE02424,
}
# The most GitHub returns at once, since projects publish dozens in one day.
ADVISORIES_PER_PAGE: Final = 100
MAX_LISTED_VERSIONS: Final = 5
MAX_ADVISORIES_RESPONSE_BYTES: Final = 16 * 1024 * 1024
MAX_ADVISORIES_SCAN_SECONDS: Final = 60.0
INSTALLED_VERSIONS_PATH_ENV: Final = "INSTALLED_VERSIONS_PATH"
MAX_INSTALLED_VERSIONS_AGE_SECONDS: Final = 24 * 60 * 60
