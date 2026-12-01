"""Availability-history writes and restock-context queries."""

from decimal import Decimal
from pathlib import Path

from rss2discord.delivery_store import DeliveryStore
from rss2discord.models import PriceSnapshot

NOW = 2_000_000_000
DAY = 86_400


def snapshot(
    *,
    product_id: str = "1",
    amount: str = "90",
    available: bool | None = True,
) -> PriceSnapshot:
    return PriceSnapshot(
        feed_id="feed",
        product_id=product_id,
        amount=Decimal(amount),
        formatted=f"{amount} MKD",
        currency="MKD",
        available=available,
    )


def seed_price_history(
    store: DeliveryStore,
    *,
    product_id: str = "1",
    amount: str = "100",
    days_ago: int = 20,
) -> None:
    with store._connection:
        store._connection.execute(
            "INSERT INTO price_history "
            "(feed_id, product_id, amount, formatted, currency, observed_at) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            (
                "feed",
                product_id,
                amount,
                f"{amount} MKD",
                "MKD",
                NOW - days_ago * DAY,
            ),
        )


def seed_availability(
    store: DeliveryStore,
    *rows: tuple[bool, int],
    product_id: str = "1",
) -> None:
    """Insert availability rows as pairs of state and seconds before NOW."""
    with store._connection:
        store._connection.executemany(
            "INSERT INTO availability_history "
            "(feed_id, product_id, available, observed_at) VALUES (?, ?, ?, ?)",
            (
                ("feed", product_id, int(available), NOW - seconds_ago)
                for available, seconds_ago in rows
            ),
        )


def availability_rows(
    store: DeliveryStore,
) -> list[tuple[str, int, int]]:
    return [
        (str(product_id), int(available), int(observed_at))
        for product_id, available, observed_at in store._connection.execute(
            "SELECT product_id, available, observed_at "
            "FROM availability_history ORDER BY product_id, observed_at",
        )
    ]


def backdate_availability(store: DeliveryStore, seconds: int) -> None:
    with store._connection:
        store._connection.execute(
            "UPDATE availability_history SET observed_at = observed_at - ?",
            (seconds,),
        )


def test_first_snapshot_records_the_baseline_state(tmp_path: Path) -> None:
    with DeliveryStore(tmp_path / "state.db") as store:
        store.upsert_price_snapshot(snapshot(amount="100", available=False))

        rows = availability_rows(store)
        assert [(product_id, available) for product_id, available, _ in rows] == [
            ("1", 0),
        ]


def test_unchanged_availability_does_not_append(tmp_path: Path) -> None:
    with DeliveryStore(tmp_path / "state.db") as store:
        store.upsert_price_snapshot(snapshot(amount="100", available=False))
        backdate_availability(store, 60)
        store.upsert_price_snapshot(snapshot(amount="100", available=False))

        assert len(availability_rows(store)) == 1


def test_availability_transition_appends_without_a_price_change(
    tmp_path: Path,
) -> None:
    with DeliveryStore(tmp_path / "state.db") as store:
        store.upsert_price_snapshot(snapshot(amount="100", available=False))
        backdate_availability(store, 60)
        store.upsert_price_snapshot(snapshot(amount="100", available=True))

        assert [available for _, available, _ in availability_rows(store)] == [0, 1]


def test_a_price_change_without_a_stock_change_does_not_append(
    tmp_path: Path,
) -> None:
    with DeliveryStore(tmp_path / "state.db") as store:
        store.upsert_price_snapshot(snapshot(amount="100", available=False))
        backdate_availability(store, 60)
        store.upsert_price_snapshot(snapshot(amount="90", available=False))

        assert len(availability_rows(store)) == 1


def test_unknown_availability_is_not_recorded(tmp_path: Path) -> None:
    with DeliveryStore(tmp_path / "state.db") as store:
        store.upsert_price_snapshot(snapshot(available=None))

        assert availability_rows(store) == []


def test_availability_becomes_known_after_an_unknown_state(tmp_path: Path) -> None:
    with DeliveryStore(tmp_path / "state.db") as store:
        store.upsert_price_snapshot(snapshot(available=None))
        backdate_availability(store, 60)
        store.upsert_price_snapshot(snapshot(available=True))

        assert [available for _, available, _ in availability_rows(store)] == [1]


def test_context_reports_the_outage_and_prior_restocks(tmp_path: Path) -> None:
    with DeliveryStore(tmp_path / "state.db") as store:
        seed_price_history(store)
        seed_availability(
            store,
            (False, 10 * DAY),
            (True, 8 * DAY),
            (False, 2 * DAY),
        )

        context = store.load_price_history_context(
            "feed",
            {"1": snapshot(amount="90")},
            now=NOW,
        )["1"]

        assert context.restock_outage_seconds == 2 * DAY
        assert context.restock_count_90d == 1


def test_context_ignores_the_transition_that_triggered_the_card(
    tmp_path: Path,
) -> None:
    with DeliveryStore(tmp_path / "state.db") as store:
        seed_price_history(store)
        seed_availability(
            store,
            (False, 10 * DAY),
            (True, 8 * DAY),
            (False, 5 * DAY),
            (True, 30),
        )

        context = store.load_price_history_context(
            "feed",
            {"1": snapshot(amount="90")},
            now=NOW,
        )["1"]

        assert context.restock_outage_seconds == 5 * DAY - 30
        assert context.restock_count_90d == 1


def test_context_omits_restock_fields_for_an_unavailable_observation(
    tmp_path: Path,
) -> None:
    with DeliveryStore(tmp_path / "state.db") as store:
        seed_price_history(store)
        seed_availability(store, (False, 10 * DAY), (True, 2 * DAY))

        context = store.load_price_history_context(
            "feed",
            {"1": snapshot(amount="90", available=False)},
            now=NOW,
        )["1"]

        assert context.restock_outage_seconds is None
        assert context.restock_count_90d is None
