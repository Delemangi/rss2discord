"""Bounded MeteoAlarm warnings API client."""

import json
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime
from typing import Any

import requests

from rss2discord.fetch_errors import FeedFetchError
from rss2discord.providers.meteoalarm.bounds import (
    MAX_METEOALARM_RESPONSE_BYTES,
    MAX_METEOALARM_WARNINGS,
    METEOALARM_LABEL,
    METEOALARM_REQUEST_SECONDS,
    METEOALARM_STREAM_CHUNK_BYTES,
    METEOALARM_USER_AGENT,
)
from rss2discord.providers.meteoalarm.models import WeatherWarning
from rss2discord.retries import parse_retry_after
from rss2discord.transports.bounded_http import read_bounded_content


class MeteoAlarmCatalogClient:
    """Fetch the active warnings of one MeteoAlarm country feed."""

    def __init__(self, language: str = "en") -> None:
        self._language = language.casefold()

    def fetch_warnings(self, url: str) -> tuple[WeatherWarning, ...]:
        try:
            with requests.get(
                url,
                headers={
                    "Accept": "application/json",
                    "User-Agent": METEOALARM_USER_AGENT,
                },
                timeout=METEOALARM_REQUEST_SECONDS,
                stream=True,
            ) as response:
                _raise_for_status(response)
                content = read_bounded_content(
                    response,
                    label=METEOALARM_LABEL,
                    max_bytes=MAX_METEOALARM_RESPONSE_BYTES,
                    chunk_bytes=METEOALARM_STREAM_CHUNK_BYTES,
                )
        except FeedFetchError:
            raise
        except (requests.ConnectionError, requests.Timeout) as error:
            raise FeedFetchError(
                METEOALARM_LABEL,
                type(error).__name__,
                retryable=True,
            ) from None
        except requests.RequestException as error:
            raise FeedFetchError(METEOALARM_LABEL, type(error).__name__) from None
        return self._parse_warnings(content)

    def _parse_warnings(self, content: bytes) -> tuple[WeatherWarning, ...]:
        try:
            payload = json.loads(content)
        except json.JSONDecodeError, UnicodeDecodeError:
            raise FeedFetchError(METEOALARM_LABEL, "InvalidResponse") from None
        if not isinstance(payload, Mapping):
            raise FeedFetchError(METEOALARM_LABEL, "InvalidResponse")
        raw_warnings = payload.get("warnings")
        if not isinstance(raw_warnings, list):
            raise FeedFetchError(METEOALARM_LABEL, "InvalidResponse")
        warnings = [
            warning
            for raw in raw_warnings[:MAX_METEOALARM_WARNINGS]
            if (warning := self._parse_warning(raw)) is not None
        ]
        # Deliver oldest first, like the RSS strategy.
        return tuple(sorted(warnings, key=lambda warning: warning.sent))

    def _parse_warning(self, raw: object) -> WeatherWarning | None:
        if not isinstance(raw, Mapping):
            return None
        alert = raw.get("alert")
        if not isinstance(alert, Mapping):
            return None
        if _text(alert.get("status")).casefold() not in {"", "actual"}:
            return None
        identifier = _text(alert.get("identifier"))
        sent = _timestamp(alert.get("sent"))
        info = self._preferred_info(alert.get("info"))
        if not identifier or sent is None or info is None:
            return None
        return WeatherWarning(
            identifier=identifier,
            message_type=_text(alert.get("msgType")) or "Alert",
            sent=sent,
            event=_text(info.get("event")),
            headline=_text(info.get("headline")),
            description=_text(info.get("description")),
            instruction=_text(info.get("instruction")),
            severity=_text(info.get("severity")),
            awareness_level=_awareness_level(info.get("parameter")),
            onset=_timestamp(info.get("onset") or info.get("effective")),
            expires=_timestamp(info.get("expires")),
            areas=_areas(info.get("area")),
            sender_name=_text(info.get("senderName")),
            web=_text(info.get("web")) or None,
        )

    def _preferred_info(self, raw_info: object) -> Mapping[Any, Any] | None:
        if not isinstance(raw_info, Sequence) or isinstance(raw_info, str):
            return None
        infos = [info for info in raw_info if isinstance(info, Mapping)]
        for info in infos:
            language = _text(info.get("language")).casefold()
            if language == self._language or language.startswith(
                f"{self._language}-",
            ):
                return info
        return infos[0] if infos else None


def _raise_for_status(response: requests.Response) -> None:
    status_code = response.status_code
    if status_code < 400:
        return
    raise FeedFetchError(
        METEOALARM_LABEL,
        "HTTPError",
        status_code=status_code,
        retryable=status_code == 429 or 500 <= status_code < 600,
        retry_after=parse_retry_after(response.headers.get("Retry-After")),
    )


def _text(value: object) -> str:
    return value.strip() if isinstance(value, str) else ""


def _timestamp(value: object) -> str | None:
    text = _text(value)
    if not text:
        return None
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=UTC)
    return parsed.astimezone(UTC).isoformat()


def _awareness_level(parameters: object) -> str:
    """Return the colour from a CAP ``awareness_level`` such as ``2; yellow; Moderate``."""
    if not isinstance(parameters, Sequence) or isinstance(parameters, str):
        return ""
    for parameter in parameters:
        if not isinstance(parameter, Mapping):
            continue
        if _text(parameter.get("valueName")).casefold() != "awareness_level":
            continue
        parts = [part.strip() for part in _text(parameter.get("value")).split(";")]
        if len(parts) >= 2 and parts[1]:
            return parts[1].capitalize()
    return ""


def _areas(raw_areas: object) -> tuple[str, ...]:
    if not isinstance(raw_areas, Sequence) or isinstance(raw_areas, str):
        return ()
    names = (
        _text(area.get("areaDesc")) for area in raw_areas if isinstance(area, Mapping)
    )
    return tuple(dict.fromkeys(name for name in names if name))
