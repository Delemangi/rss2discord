"""Immutable request and response limits for MeteoAlarm warning scans."""

from typing import Final

METEOALARM_LABEL: Final = "MeteoAlarm"
METEOALARM_FALLBACK_LINK: Final = "https://meteoalarm.org/"
METEOALARM_USER_AGENT: Final = (
    "rss2discord/0.1 (+https://github.com/Delemangi/rss2discord)"
)
MAX_METEOALARM_WARNINGS: Final = 500
MAX_METEOALARM_RESPONSE_BYTES: Final = 4 * 1_048_576
METEOALARM_REQUEST_SECONDS: Final = 30
METEOALARM_STREAM_CHUNK_BYTES: Final = 65_536
