"""Bounded Open-Meteo air-quality API client."""

import json
from collections.abc import Callable
from urllib.parse import urlsplit

from pydantic import ValidationError

from rss2discord.fetch_errors import FeedFetchError
from rss2discord.providers.air_quality.bounds import (
    AIR_QUALITY_HOST,
    AIR_QUALITY_LABEL,
    AIR_QUALITY_PATH,
    MAX_AIR_QUALITY_RESPONSE_BYTES,
)
from rss2discord.providers.air_quality.models import (
    AirQualityReading,
    AirQualityResponse,
)
from rss2discord.transports.paced_scan import fetch_bounded

FetchBytes = Callable[[str], bytes]


class AirQualityClient:
    """Fetch the current air-quality observation for one location."""

    def __init__(self, fetch: FetchBytes | None = None) -> None:
        self._fetch = fetch or _fetch_content

    def fetch_reading(self, url: str) -> AirQualityReading:
        validate_air_quality_url(url)
        return _parse_reading(self._fetch(url))


def validate_air_quality_url(url: str) -> str:
    try:
        parsed = urlsplit(url)
        port = parsed.port
    except ValueError:
        raise FeedFetchError(AIR_QUALITY_LABEL, "InvalidUrl") from None
    if (
        parsed.scheme != "https"
        or parsed.hostname != AIR_QUALITY_HOST
        or port not in {None, 443}
        or parsed.path != AIR_QUALITY_PATH
        or parsed.username is not None
        or parsed.password is not None
        or parsed.fragment
    ):
        raise FeedFetchError(AIR_QUALITY_LABEL, "InvalidUrl")
    return url


def _fetch_content(url: str) -> bytes:
    return fetch_bounded(
        url,
        label=AIR_QUALITY_LABEL,
        max_bytes=MAX_AIR_QUALITY_RESPONSE_BYTES,
    )


def _parse_reading(content: bytes) -> AirQualityReading:
    try:
        payload = json.loads(content)
        response = AirQualityResponse.model_validate(payload)
    except json.JSONDecodeError, UnicodeDecodeError, ValidationError:
        raise FeedFetchError(AIR_QUALITY_LABEL, "InvalidResponse") from None
    current = response.current
    if not current.time.strip():
        raise FeedFetchError(AIR_QUALITY_LABEL, "InvalidResponse")
    values = (
        current.european_aqi,
        current.pm10,
        current.pm2_5,
        current.us_aqi,
    )
    if any(value < 0 for value in values):
        raise FeedFetchError(AIR_QUALITY_LABEL, "InvalidResponse")
    return AirQualityReading(
        observed_at=current.time,
        timezone=response.timezone,
        european_aqi=current.european_aqi,
        pm10=current.pm10,
        pm2_5=current.pm2_5,
        us_aqi=current.us_aqi,
    )
