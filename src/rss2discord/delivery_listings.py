"""Classified marketplace listings and the typical prices derived from them."""

import sqlite3
import statistics
from dataclasses import dataclass, field
from typing import Final

# Words that describe a listing without changing which product it is.
_NOISE_WORDS: Final = frozenset({"ram", "storage", "memory"})


def listing_item_key(item: str) -> str:
    """Match listings of one product however the model ordered its details."""
    words = {word for word in item.casefold().split() if word not in _NOISE_WORDS}
    return " ".join(sorted(words))


@dataclass(frozen=True, slots=True)
class ListingObservation:
    feed_id: str
    entry_id: str
    item: str
    condition: str
    amount_mkd: int
    observed_at: int
    item_key: str = field(init=False)

    def __post_init__(self) -> None:
        object.__setattr__(self, "item_key", listing_item_key(self.item))


@dataclass(frozen=True, slots=True)
class TypicalPrice:
    median_mkd: int
    samples: int


class ListingObservationRepository:
    """Record classified listings and answer typical-price queries."""

    def __init__(self, connection: sqlite3.Connection) -> None:
        self._connection = connection

    def record(self, observation: ListingObservation) -> bool:
        """Store one listing once; a repeat of the same entry is ignored."""
        with self._connection:
            inserted = self._connection.execute(
                "INSERT OR IGNORE INTO listing_observations "
                "(feed_id, entry_id, item, item_key, condition, amount_mkd, "
                "observed_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
                (
                    observation.feed_id,
                    observation.entry_id,
                    observation.item,
                    observation.item_key,
                    observation.condition,
                    observation.amount_mkd,
                    observation.observed_at,
                ),
            ).rowcount
        return inserted > 0

    def typical_price(
        self,
        observation: ListingObservation,
        *,
        since: int,
    ) -> TypicalPrice | None:
        """Return the median of the distinct prices other listings asked.

        Sellers repost one ad under new IDs, so identical prices count once;
        otherwise a single reposted ad could supply every sample on its own.
        """
        amounts = [
            int(row[0])
            for row in self._connection.execute(
                "SELECT DISTINCT amount_mkd FROM listing_observations "
                "WHERE item_key = ? AND condition = ? AND observed_at >= ? "
                "AND NOT (feed_id = ? AND entry_id = ?)",
                (
                    observation.item_key,
                    observation.condition,
                    since,
                    observation.feed_id,
                    observation.entry_id,
                ),
            )
        ]
        if not amounts:
            return None
        return TypicalPrice(
            median_mkd=round(statistics.median(amounts)),
            samples=len(amounts),
        )

    def deal_recently_posted(
        self,
        observation: ListingObservation,
        *,
        since: int,
    ) -> bool:
        """Report whether a repost of this deal was already posted."""
        row = self._connection.execute(
            "SELECT 1 FROM listing_observations WHERE item_key = ? "
            "AND condition = ? AND amount_mkd = ? AND deal_posted_at >= ? LIMIT 1",
            (
                observation.item_key,
                observation.condition,
                observation.amount_mkd,
                since,
            ),
        ).fetchone()
        return row is not None

    def mark_deal_posted(self, observation: ListingObservation, posted_at: int) -> None:
        with self._connection:
            self._connection.execute(
                "UPDATE listing_observations SET deal_posted_at = ? "
                "WHERE feed_id = ? AND entry_id = ?",
                (posted_at, observation.feed_id, observation.entry_id),
            )

    def prune(self, cutoff: int) -> int:
        with self._connection:
            return max(
                0,
                self._connection.execute(
                    "DELETE FROM listing_observations WHERE observed_at < ?",
                    (cutoff,),
                ).rowcount,
            )
