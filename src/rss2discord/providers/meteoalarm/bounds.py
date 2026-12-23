"""Immutable request and response limits for MeteoAlarm warning scans."""

from typing import Final

METEOALARM_LABEL: Final = "MeteoAlarm"
METEOALARM_FALLBACK_LINK: Final = "https://meteoalarm.org/"
MAX_METEOALARM_WARNINGS: Final = 500
MAX_METEOALARM_RESPONSE_BYTES: Final = 4 * 1_048_576
