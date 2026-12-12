"""Price-history schema creation, first-creation backfill, and idempotence."""

import sqlite3
from contextlib import closing
from pathlib import Path

from rss2discord.delivery_schema import initialize_schema

EXPECTED_COLUMNS = (
    "feed_id",
    "product_id",
    "amount",
    "formatted",
    "currency",
    "observed_at",
)
INSERT_SNAPSHOT = (
    "INSERT INTO price_snapshots "
    "(feed_id, product_id, amount, formatted, currency, updated_at) "
    "VALUES (?, ?, ?, ?, ?, ?)"
)
INSERT_HISTORY = (
    "INSERT INTO price_history "
    "(feed_id, product_id, amount, formatted, currency, observed_at) "
    "VALUES (?, ?, ?, ?, ?, ?)"
)
INSERT_HISTORY_IGNORE = INSERT_HISTORY.replace("INSERT INTO", "INSERT OR IGNORE INTO")


def _table_exists(connection: sqlite3.Connection, name: str) -> bool:
    row = connection.execute(
        "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?",
        (name,),
    ).fetchone()
    return row is not None


def _history_rows(
    connection: sqlite3.Connection,
) -> list[tuple[str, str, str, str, str, int]]:
    return [
        (
            str(feed_id),
            str(product_id),
            str(amount),
            str(formatted),
            str(currency),
            int(observed_at),
        )
        for feed_id, product_id, amount, formatted, currency, observed_at in (
            connection.execute(
                "SELECT feed_id, product_id, amount, formatted, currency, observed_at "
                "FROM price_history ORDER BY feed_id, product_id, observed_at",
            )
        )
    ]


def _extreme_rows(
    connection: sqlite3.Connection,
) -> list[tuple[str, str, str, str, str, str, str, int]]:
    return [
        (
            str(feed_id),
            str(product_id),
            str(currency),
            str(first_observed_at),
            str(low_amount),
            str(low_formatted),
            str(high_amount),
            int(high_observed_at),
        )
        for (
            feed_id,
            product_id,
            currency,
            first_observed_at,
            low_amount,
            low_formatted,
            high_amount,
            high_observed_at,
        ) in connection.execute(
            "SELECT feed_id, product_id, currency, first_observed_at, "
            "low_amount, low_formatted, high_amount, high_observed_at "
            "FROM price_extremes ORDER BY feed_id, product_id, currency",
        )
    ]


def test_fresh_schema_creates_an_empty_price_history_table(tmp_path: Path) -> None:
    with closing(sqlite3.connect(tmp_path / "state.db")) as connection, connection:
        initialize_schema(connection)

        assert _table_exists(connection, "price_history")
        assert _history_rows(connection) == []
        columns = connection.execute("PRAGMA table_info(price_history)").fetchall()
        assert tuple(str(row[1]) for row in columns) == EXPECTED_COLUMNS
        assert tuple(str(row[1]) for row in columns if row[5]) == (
            "feed_id",
            "product_id",
            "observed_at",
        )
        sql = connection.execute(
            "SELECT sql FROM sqlite_master WHERE name = 'price_history'",
        ).fetchone()[0]
        assert "WITHOUT ROWID" in str(sql)


def test_fresh_schema_creates_an_empty_price_extremes_table(tmp_path: Path) -> None:
    with closing(sqlite3.connect(tmp_path / "state.db")) as connection, connection:
        initialize_schema(connection)

        assert _table_exists(connection, "price_extremes")
        assert _extreme_rows(connection) == []


def test_price_extremes_are_backfilled_from_existing_history(
    tmp_path: Path,
) -> None:
    database = tmp_path / "state.db"
    with closing(sqlite3.connect(database)) as connection, connection:
        initialize_schema(connection)
        connection.execute("DROP TABLE price_extremes")
        connection.executemany(
            INSERT_HISTORY,
            (
                ("feed", "1", "120", "120 MKD", "MKD", 50),
                ("feed", "1", "80", "80 MKD", "MKD", 200),
                ("feed", "1", "100", "100 MKD", "MKD", 100),
            ),
        )
        connection.commit()

    with closing(sqlite3.connect(database)) as connection, connection:
        initialize_schema(connection)
        initialize_schema(connection)

        assert _extreme_rows(connection) == [
            ("feed", "1", "MKD", "50", "80", "80 MKD", "120", 50),
        ]


def test_first_initialization_backfills_one_baseline_per_snapshot(
    tmp_path: Path,
) -> None:
    database = tmp_path / "state.db"
    with closing(sqlite3.connect(database)) as connection, connection:
        initialize_schema(connection)
        connection.execute("DROP TABLE price_history")
        connection.executemany(
            INSERT_SNAPSHOT,
            (
                ("feed-a", "1", "100", "100 MKD", "MKD", 1_700_000_000),
                ("feed-b", "2", "50", "50 EUR", "EUR", 1_700_000_500),
            ),
        )

    with closing(sqlite3.connect(database)) as connection, connection:
        initialize_schema(connection)
        assert _history_rows(connection) == [
            ("feed-a", "1", "100", "100 MKD", "MKD", 1_700_000_000),
            ("feed-b", "2", "50", "50 EUR", "EUR", 1_700_000_500),
        ]


def test_reinitialization_neither_duplicates_nor_resurrects_rows(
    tmp_path: Path,
) -> None:
    database = tmp_path / "state.db"
    with closing(sqlite3.connect(database)) as connection, connection:
        initialize_schema(connection)
        connection.execute("DROP TABLE price_history")
        connection.execute(
            INSERT_SNAPSHOT,
            ("feed", "1", "100", "100 MKD", "MKD", 1_700_000_000),
        )

    with closing(sqlite3.connect(database)) as connection, connection:
        initialize_schema(connection)
        initialize_schema(connection)
        assert len(_history_rows(connection)) == 1

        connection.execute("DELETE FROM price_history")
        connection.commit()

    with closing(sqlite3.connect(database)) as connection, connection:
        initialize_schema(connection)
        assert _history_rows(connection) == []


def test_availability_history_table_is_created(tmp_path: Path) -> None:
    with closing(sqlite3.connect(tmp_path / "state.db")) as connection, connection:
        initialize_schema(connection)
        initialize_schema(connection)

        columns = [
            str(row[1])
            for row in connection.execute(
                "PRAGMA table_info(availability_history)",
            )
        ]

    assert columns == ["feed_id", "product_id", "available", "observed_at"]


def test_primary_key_rejects_a_duplicate_observation(tmp_path: Path) -> None:
    with closing(sqlite3.connect(tmp_path / "state.db")) as connection, connection:
        initialize_schema(connection)
        row = ("feed", "1", "100", "100 MKD", "MKD", 1_700_000_000)
        connection.execute(INSERT_HISTORY, row)
        connection.execute(INSERT_HISTORY_IGNORE, row)
        assert len(_history_rows(connection)) == 1

        try:
            connection.execute(INSERT_HISTORY, row)
        except sqlite3.IntegrityError:
            pass
        else:  # pragma: no cover - the primary key must reject duplicates
            raise AssertionError("duplicate observation was accepted")
