"""EMSC earthquake strategy."""

from typing import Final, final, override
from urllib.parse import quote

from rss2discord.models import EntryData, EntryId, SourceMetric
from rss2discord.providers.emsc.bounds import EMSC_EVENT_URL, EMSC_LABEL
from rss2discord.providers.emsc.catalog import EmscCatalogClient
from rss2discord.providers.emsc.models import EarthquakeEvent
from rss2discord.transports.base import ScraperStrategy

REGION_LOWERCASE_WORDS: Final = frozenset({"of", "and", "the", "de", "del", "la"})
# Highest band first: minor quakes are grey, felt ones yellow, then orange and
# red as damage becomes likely.
MAGNITUDE_COLORS: Final = (
    (5.0, 0xE02424),
    (4.0, 0xFF8C00),
    (3.0, 0xFFD60A),
    (0.0, 0x99AAB5),
)


@final
class EmscStrategy(ScraperStrategy):
    """Discover earthquakes from a configurable EMSC FDSN event query."""

    seed_existing_on_first_fetch = True

    def __init__(self) -> None:
        self._client = EmscCatalogClient()

    @override
    def fetch_entries(self, url: str) -> tuple[list[EarthquakeEvent], str]:
        return list(self._client.fetch_events(url)), EMSC_LABEL

    @override
    def get_entry_id(self, entry: EarthquakeEvent) -> EntryId:
        return EntryId(entry.event_id)

    @override
    def get_entry_data(self, entry: EarthquakeEvent) -> EntryData:
        magnitude = f"{entry.magnitude:.1f}"
        metrics = [SourceMetric(label="Depth", value=f"{entry.depth_km:g} km")]
        if entry.magnitude_type:
            metrics.append(
                SourceMetric(label="Magnitude type", value=entry.magnitude_type),
            )
        return EntryData(
            title=f"M {magnitude} — {_region_name(entry.region)}",
            link=EMSC_EVENT_URL.format(event_id=quote(entry.event_id, safe="")),
            # The reporting agency is the footer byline.
            description="",
            author=entry.author,
            timestamp=entry.time,
            source_metrics=tuple(metrics),
            accent_color=_magnitude_color(entry.magnitude),
        )


def _region_name(region: str) -> str:
    """Turn EMSC's "REPUBLIC OF NORTH MACEDONIA" into "Republic of North Macedonia"."""
    if region != region.upper():
        return region
    words = region.casefold().split(" ")
    return " ".join(
        word
        if index and word in REGION_LOWERCASE_WORDS
        # str.title also capitalises after hyphens and apostrophes.
        else word.title()
        for index, word in enumerate(words)
    )


def _magnitude_color(magnitude: float) -> int:
    """Colour the card by how strongly the quake is likely to be felt."""
    for floor, color in MAGNITUDE_COLORS:
        if magnitude >= floor:
            return color
    return MAGNITUDE_COLORS[-1][1]
