"""Startup VACUUM runs only when pruning freed real space."""

import sqlite3
from contextlib import closing
from pathlib import Path

from rss2discord.delivery_store import DeliveryStore


def _wal_size(database_path: Path) -> int:
    wal = database_path.with_name(f"{database_path.name}-wal")
    return wal.stat().st_size if wal.exists() else 0


def _page_count(database_path: Path) -> int:
    with closing(sqlite3.connect(database_path)) as connection:
        return int(connection.execute("PRAGMA page_count").fetchone()[0])


def _fill(store: DeliveryStore, count: int) -> None:
    store.mark_delivered_many(
        "feed",
        tuple(f"entry-{index:06d}" for index in range(count)),
    )


def test_vacuum_skips_a_database_with_little_free_space(tmp_path: Path) -> None:
    # Given a database with nothing pruned
    database_path = tmp_path / "state.db"
    with DeliveryStore(database_path) as store:
        _fill(store, 2_000)

        # When
        ran = store.vacuum()

    # Then
    assert ran is False


def test_vacuum_compacts_and_truncates_the_wal_when_much_is_free(
    tmp_path: Path,
) -> None:
    # Given most rows deleted, leaving most pages free
    database_path = tmp_path / "state.db"
    with DeliveryStore(database_path) as store:
        _fill(store, 20_000)
        with closing(sqlite3.connect(database_path)) as other, other:
            other.execute(
                "DELETE FROM delivered_entries WHERE entry_id > 'entry-001000'",
            )
        pages_before = _page_count(database_path)

        # When
        ran = store.vacuum()

        # Then the file shrinks and the rewrite does not linger in the WAL
        assert ran is True
        assert _wal_size(database_path) == 0
        assert _page_count(database_path) < pages_before / 2
