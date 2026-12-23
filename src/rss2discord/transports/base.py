import re
from abc import ABC, abstractmethod
from collections.abc import Callable
from datetime import UTC, datetime
from html import unescape
from typing import Any

from rss2discord.fetch_errors import FeedFetchError
from rss2discord.models import EntryData, EntryId

__all__ = ("FeedFetchError", "ScraperStrategy")

MAX_DESCRIPTION_LENGTH = 2000


class ScraperStrategy(ABC):
    allow_missing_timestamp_after_complete_baseline = False
    seed_existing_on_first_fetch = False
    require_entries_for_initialization = False
    # Providers whose entry IDs grow over time can use the persisted feed
    # watermark to suppress older entries that resurface in an update-ordered
    # listing.
    uses_monotonic_entry_ids = False
    # Bump when an entry-ID scheme changes so the current window is rebaselined
    # silently instead of replaying every entry once.
    entry_id_scheme_version = 1

    @abstractmethod
    def fetch_entries(self, url: str) -> tuple[list[Any], str]:
        """
        Fetch entries from the given URL.

        Args:
            url: The URL to scrape

        Returns:
            A tuple of (entries list, source title)
        """

    @abstractmethod
    def get_entry_id(self, entry: Any) -> EntryId | None:  # noqa: ANN401
        """
        Get the stable typed identifier for an entry.

        Args:
            entry: The entry object

        Returns:
            The entry ID, or None when no stable identifier is available
        """

    @abstractmethod
    def get_entry_data(self, entry: Any) -> EntryData:  # noqa: ANN401
        """
        Extract an EntryData value for a Discord webhook.

        Args:
            entry: The entry object

        Returns:
            The normalized entry data
        """

    def restore_position(  # noqa: B027
        self,
        url: str,
        load_delivered_ids: Callable[[], set[str]],
    ) -> None:
        """Pick up where the last run stopped, before a scan of the given URL.

        Only providers that remember how far they have read need this.
        """

    def get_initialization_entry_ids(self, entries: list[Any]) -> set[EntryId]:
        """Return all stable IDs that belong in the first-fetch baseline."""
        return {
            entry_id
            for entry in entries
            if (entry_id := self.get_entry_id(entry)) is not None
        }

    def get_entry_timestamp(self, entry: Any) -> str | None:  # noqa: ANN401
        """Return the source timestamp used for feed staleness checks."""
        return self.get_entry_data(entry).timestamp

    @staticmethod
    def _clean_html(text: str) -> str:
        if not text:
            return ""

        text = re.sub(r"<!--.*?-->", "", text, flags=re.DOTALL)
        text = re.sub(r"<br\s*/?>", "\n", text, flags=re.IGNORECASE)
        text = re.sub(r"<p>", "\n", text, flags=re.IGNORECASE)
        text = re.sub(r"</p>", "\n", text, flags=re.IGNORECASE)
        text = re.sub(r"<[^>]+>", "", text)
        text = unescape(text)
        text = text.replace("&#32;", " ")
        text = re.sub(r"\n{3,}", "\n\n", text)
        return text.strip()

    @staticmethod
    def _truncate(text: str, max_length: int = MAX_DESCRIPTION_LENGTH) -> str:
        if len(text) > max_length:
            return text[: max_length - 3] + "..."
        return text

    @staticmethod
    def _parse_timestamp(timestamp: Any) -> str | None:  # noqa: ANN401
        """Convert various timestamp formats to ISO format string.

        Supports datetime objects, ISO format strings, and numeric
        (Unix epoch) timestamps. Returns None when conversion fails.
        """
        match timestamp:
            case datetime() as parsed_datetime:
                if parsed_datetime.tzinfo is None:
                    parsed_datetime = parsed_datetime.replace(tzinfo=UTC)
                return parsed_datetime.isoformat()
            case str() as timestamp_string:
                try:
                    parsed_datetime = datetime.fromisoformat(timestamp_string)
                except ValueError:
                    return None
                if parsed_datetime.tzinfo is None:
                    parsed_datetime = parsed_datetime.replace(tzinfo=UTC)
                return parsed_datetime.isoformat()
            case int() | float() as epoch:
                try:
                    return datetime.fromtimestamp(epoch, tz=UTC).isoformat()
                except OSError, OverflowError, ValueError:
                    return None
            case _:
                return None
