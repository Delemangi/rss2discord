"""MeteoAlarm warning value objects."""

from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class WeatherWarning:
    """One CAP alert from a MeteoAlarm country feed, in one language."""

    identifier: str
    message_type: str
    sent: str
    event: str
    headline: str
    description: str
    instruction: str
    severity: str
    awareness_level: str
    onset: str | None
    expires: str | None
    areas: tuple[str, ...]
    sender_name: str
    web: str | None
