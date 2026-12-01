"""Price-history retention keeps history for products that are still observed."""

import time
from pathlib import Path

from rss2discord.delivery_store import DeliveryStore

RETENTION_DAYS = 90
DAY = 86_400
NOW = int(time.time())
OLD = NOW - (RETENTION_DAYS + 30) * DAY

INSERT_HISTORY = (
    "INSERT INTO price_history "
    "(feed_id, product_id, amount, formatted, currency, observed_at) "
    "VALUES (?, ?, ?, ?, ?, ?)"
)
INSERT_SNAPSHOT = (
    "INSERT INTO price_snapshots "
    "(feed_id, product_id, amount, formatted, currency, last_seen_at) "
    "VALUES (?, ?, ?, ?, ?, ?)"
)
INSERT_EXTREME = (
    "INSERT INTO price_extremes "
    "(feed_id, product_id, currency, first_observed_at, last_observed_at, "
    "low_amount, low_formatted, low_observed_at, "
    "high_amount, high_formatted, high_observed_at) "
    "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)"
)
INSERT_AVAILABILITY = (
    "INSERT INTO availability_history "
    "(feed_id, product_id, available, observed_at) VALUES (?, ?, ?, ?)"
)


def insert_history(
    store: DeliveryStore,
    product_id: str,
    amount: str,
    observed_at: int,
) -> None:
    with store._connection:
        store._connection.execute(
            INSERT_HISTORY,
            ("feed", product_id, amount, f"{amount} MKD", "MKD", observed_at),
        )


def insert_snapshot(
    store: DeliveryStore,
    product_id: str,
    last_seen_at: int,
) -> None:
    with store._connection:
        store._connection.execute(
            INSERT_SNAPSHOT,
            ("feed", product_id, "100", "100 MKD", "MKD", last_seen_at),
        )


def history_rows(store: DeliveryStore) -> list[tuple[str, int]]:
    return [
        (str(product_id), int(observed_at))
        for product_id, observed_at in store._connection.execute(
            "SELECT product_id, observed_at FROM price_history "
            "ORDER BY product_id, observed_at",
        )
    ]


def insert_extreme(
    store: DeliveryStore,
    product_id: str,
    low: str,
    high: str,
) -> None:
    with store._connection:
        store._connection.execute(
            INSERT_EXTREME,
            (
                "feed",
                product_id,
                "MKD",
                NOW - 800 * DAY,
                NOW - DAY,
                low,
                f"{low} MKD",
                NOW - 800 * DAY,
                high,
                f"{high} MKD",
                NOW - DAY,
            ),
        )


def extreme_rows(store: DeliveryStore) -> list[tuple[str, str, str]]:
    return [
        (str(product_id), str(low), str(high))
        for product_id, low, high in store._connection.execute(
            "SELECT product_id, low_amount, high_amount FROM price_extremes "
            "ORDER BY product_id",
        )
    ]


def insert_availability(
    store: DeliveryStore,
    product_id: str,
    available: bool,
    observed_at: int,
) -> None:
    with store._connection:
        store._connection.execute(
            INSERT_AVAILABILITY,
            ("feed", product_id, int(available), observed_at),
        )


def availability_rows(store: DeliveryStore) -> list[tuple[str, int, int]]:
    return [
        (str(product_id), int(available), int(observed_at))
        for product_id, available, observed_at in store._connection.execute(
            "SELECT product_id, available, observed_at FROM availability_history "
            "ORDER BY product_id, observed_at",
        )
    ]


def test_old_history_for_observed_products_is_kept(tmp_path: Path) -> None:
    with DeliveryStore(tmp_path / "state.db") as store:
        insert_history(store, "1", "100", OLD - 100)
        insert_history(store, "1", "90", OLD)
        insert_history(store, "1", "80", NOW - DAY)
        insert_snapshot(store, "1", NOW - DAY)

        result = store.prune_old_records(retention_days=RETENTION_DAYS)

        assert result.price_history == 0
        assert result.total == 0
        assert history_rows(store) == [
            ("1", OLD - 100),
            ("1", OLD),
            ("1", NOW - DAY),
        ]


def test_history_for_idle_products_is_pruned_with_the_snapshot(
    tmp_path: Path,
) -> None:
    with DeliveryStore(tmp_path / "state.db") as store:
        insert_history(store, "2", "50", OLD - 200)
        insert_history(store, "2", "40", OLD - 100)
        insert_snapshot(store, "2", OLD - 100)

        result = store.prune_old_records(retention_days=RETENTION_DAYS)

        assert result.price_history == 2
        assert result.price_snapshots == 1
        assert history_rows(store) == []
        assert (
            store._connection.execute(
                "SELECT COUNT(*) FROM price_snapshots",
            ).fetchone()[0]
            == 0
        )


def test_history_beyond_two_years_is_pruned_but_extremes_remain(
    tmp_path: Path,
) -> None:
    with DeliveryStore(tmp_path / "state.db") as store:
        insert_history(store, "1", "50", NOW - 800 * DAY)
        insert_history(store, "1", "120", NOW - 40 * DAY)
        insert_snapshot(store, "1", NOW)
        insert_extreme(store, "1", "50", "120")

        result = store.prune_old_records(retention_days=RETENTION_DAYS)

        assert result.price_history == 1
        assert history_rows(store) == [("1", NOW - 40 * DAY)]
        assert extreme_rows(store) == [("1", "50", "120")]


def test_extremes_for_idle_products_are_pruned_with_the_snapshot(
    tmp_path: Path,
) -> None:
    with DeliveryStore(tmp_path / "state.db") as store:
        insert_history(store, "2", "50", OLD - 200)
        insert_snapshot(store, "2", OLD - 100)
        insert_extreme(store, "2", "50", "90")

        result = store.prune_old_records(retention_days=RETENTION_DAYS)

        assert result.price_history == 1
        assert result.price_extremes == 1
        assert history_rows(store) == []
        assert extreme_rows(store) == []


def test_recent_history_is_untouched(tmp_path: Path) -> None:
    with DeliveryStore(tmp_path / "state.db") as store:
        insert_history(store, "1", "100", NOW - DAY)
        insert_history(store, "1", "90", NOW)
        insert_snapshot(store, "1", NOW)

        result = store.prune_old_records(retention_days=RETENTION_DAYS)

        assert result.price_history == 0
        assert result.total == 0
        assert history_rows(store) == [("1", NOW - DAY), ("1", NOW)]


def test_zero_day_retention_is_a_no_op(tmp_path: Path) -> None:
    with DeliveryStore(tmp_path / "state.db") as store:
        insert_history(store, "1", "100", OLD - 100)
        insert_history(store, "1", "90", OLD)
        insert_snapshot(store, "1", OLD)

        result = store.prune_old_records(retention_days=0)

        assert result.price_history == 0
        assert result.total == 0
        assert history_rows(store) == [("1", OLD - 100), ("1", OLD)]


def test_old_availability_rows_keep_the_newest_for_observed_products(
    tmp_path: Path,
) -> None:
    ancient = NOW - 800 * DAY
    with DeliveryStore(tmp_path / "state.db") as store:
        insert_snapshot(store, "1", NOW - DAY)
        insert_availability(store, "1", False, ancient - 100)
        insert_availability(store, "1", True, ancient)
        insert_availability(store, "1", False, NOW - DAY)

        result = store.prune_old_records(retention_days=RETENTION_DAYS)

        assert result.availability_history == 2
        assert availability_rows(store) == [("1", 0, NOW - DAY)]


def test_availability_rows_for_idle_products_are_pruned_with_the_snapshot(
    tmp_path: Path,
) -> None:
    with DeliveryStore(tmp_path / "state.db") as store:
        insert_snapshot(store, "2", OLD - 100)
        insert_availability(store, "2", False, OLD - 200)
        insert_availability(store, "2", True, OLD - 100)

        result = store.prune_old_records(retention_days=RETENTION_DAYS)

        assert result.availability_history == 2
        assert availability_rows(store) == []
