"""Atomic price-snapshot and history row writers shared by repositories."""

from __future__ import annotations

import sqlite3
import time
from collections.abc import Iterable

from rss2discord.models import PriceSnapshot
from rss2discord.price_amount import canonicalize_price_amount

_SNAPSHOT_LOOKUP_CHUNK = 500

_SNAPSHOT_ROW = tuple[str, str, str, str, str, int | None]
_EXISTING_ROW = tuple[str, str, int | None]


def _existing_snapshot_prices(
    connection: sqlite3.Connection,
    feed_id: str,
    product_ids: Iterable[str],
) -> dict[str, _EXISTING_ROW]:
    """Read the persisted amount, currency, and availability per product."""
    existing: dict[str, _EXISTING_ROW] = {}
    pending = tuple(product_ids)
    for start in range(0, len(pending), _SNAPSHOT_LOOKUP_CHUNK):
        chunk = pending[start : start + _SNAPSHOT_LOOKUP_CHUNK]
        placeholders = ", ".join("?" for _ in chunk)
        rows = connection.execute(
            "SELECT product_id, amount, currency, available "  # noqa: S608
            "FROM price_snapshots "
            f"WHERE feed_id = ? AND product_id IN ({placeholders})",
            (feed_id, *chunk),
        )
        existing.update(
            (
                str(product_id),
                (
                    str(amount),
                    str(currency),
                    None if available is None else int(available),
                ),
            )
            for product_id, amount, currency, available in rows
        )
    return existing


def _existing_prices_by_feed(
    connection: sqlite3.Connection,
    snapshots: Iterable[_SNAPSHOT_ROW],
) -> dict[tuple[str, str], _EXISTING_ROW]:
    """Look up persisted prices and availability per feed with a bounded IN."""
    by_feed: dict[str, list[str]] = {}
    for feed_id, product_id, _amount, _formatted, _currency, _available in snapshots:
        by_feed.setdefault(feed_id, []).append(product_id)
    existing: dict[tuple[str, str], _EXISTING_ROW] = {}
    for feed_id, product_ids in by_feed.items():
        existing.update(
            ((feed_id, product_id), value)
            for product_id, value in _existing_snapshot_prices(
                connection,
                feed_id,
                product_ids,
            ).items()
        )
    return existing


def _append_price_history(
    connection: sqlite3.Connection,
    snapshots: Iterable[_SNAPSHOT_ROW],
    existing: dict[tuple[str, str], _EXISTING_ROW],
) -> None:
    """Record one history row per new or amount/currency-changing snapshot."""
    observed_at = int(time.time())
    rows: list[tuple[str, str, str, str, str, int]] = []
    for feed_id, product_id, amount, formatted, currency, _available in snapshots:
        previous = existing.get((feed_id, product_id))
        if previous is not None and previous[:2] == (amount, currency):
            continue
        rows.append((feed_id, product_id, amount, formatted, currency, observed_at))
    connection.executemany(
        "INSERT OR IGNORE INTO price_history "
        "(feed_id, product_id, amount, formatted, currency, observed_at) "
        "VALUES (?, ?, ?, ?, ?, ?)",
        rows,
    )
    _upsert_price_extremes(connection, rows)


def _append_availability_history(
    connection: sqlite3.Connection,
    snapshots: Iterable[_SNAPSHOT_ROW],
    existing: dict[tuple[str, str], _EXISTING_ROW],
) -> None:
    """Record the first observed stock state and every later transition."""
    observed_at = int(time.time())
    rows: list[tuple[str, str, int, int]] = []
    for feed_id, product_id, _amount, _formatted, _currency, available in snapshots:
        if available is None:
            continue
        previous = existing.get((feed_id, product_id))
        if previous is not None and previous[2] == available:
            continue
        rows.append((feed_id, product_id, available, observed_at))
    if not rows:
        return
    connection.executemany(
        "INSERT OR IGNORE INTO availability_history "
        "(feed_id, product_id, available, observed_at) VALUES (?, ?, ?, ?)",
        rows,
    )


def _upsert_price_extremes(
    connection: sqlite3.Connection,
    rows: list[tuple[str, str, str, str, str, int]],
) -> None:
    """Keep durable all-time extremes even after raw history is pruned."""
    if not rows:
        return
    connection.executemany(
        "INSERT INTO price_extremes "
        "(feed_id, product_id, currency, first_observed_at, last_observed_at, "
        "low_amount, low_formatted, low_observed_at, "
        "high_amount, high_formatted, high_observed_at) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?) "
        "ON CONFLICT(feed_id, product_id, currency) DO UPDATE SET "
        "first_observed_at = MIN(price_extremes.first_observed_at, excluded.first_observed_at), "
        "last_observed_at = MAX(price_extremes.last_observed_at, excluded.last_observed_at), "
        "low_amount = CASE WHEN CAST(excluded.low_amount AS NUMERIC) "
        "< CAST(price_extremes.low_amount AS NUMERIC) "
        "THEN excluded.low_amount ELSE price_extremes.low_amount END, "
        "low_formatted = CASE WHEN CAST(excluded.low_amount AS NUMERIC) "
        "< CAST(price_extremes.low_amount AS NUMERIC) "
        "THEN excluded.low_formatted ELSE price_extremes.low_formatted END, "
        "low_observed_at = CASE WHEN CAST(excluded.low_amount AS NUMERIC) "
        "< CAST(price_extremes.low_amount AS NUMERIC) "
        "THEN excluded.low_observed_at ELSE price_extremes.low_observed_at END, "
        "high_amount = CASE WHEN CAST(excluded.high_amount AS NUMERIC) "
        "> CAST(price_extremes.high_amount AS NUMERIC) "
        "THEN excluded.high_amount ELSE price_extremes.high_amount END, "
        "high_formatted = CASE WHEN CAST(excluded.high_amount AS NUMERIC) "
        "> CAST(price_extremes.high_amount AS NUMERIC) "
        "THEN excluded.high_formatted ELSE price_extremes.high_formatted END, "
        "high_observed_at = CASE WHEN CAST(excluded.high_amount AS NUMERIC) "
        "> CAST(price_extremes.high_amount AS NUMERIC) "
        "THEN excluded.high_observed_at ELSE price_extremes.high_observed_at END",
        (
            (
                feed_id,
                product_id,
                currency,
                observed_at,
                observed_at,
                amount,
                formatted,
                observed_at,
                amount,
                formatted,
                observed_at,
            )
            for feed_id, product_id, amount, formatted, currency, observed_at in rows
        ),
    )


def touch_price_snapshots(
    connection: sqlite3.Connection,
    feed_id: str,
    product_ids: Iterable[str],
    *,
    seen_at: int | None = None,
) -> None:
    """Mark observed products as seen inside the caller's transaction."""
    ids = tuple(product_ids)
    if not ids:
        return
    observed_at = int(time.time()) if seen_at is None else seen_at
    for start in range(0, len(ids), _SNAPSHOT_LOOKUP_CHUNK):
        chunk = ids[start : start + _SNAPSHOT_LOOKUP_CHUNK]
        placeholders = ", ".join("?" for _ in chunk)
        connection.execute(
            "UPDATE price_snapshots SET last_seen_at = ? "  # noqa: S608
            f"WHERE feed_id = ? AND product_id IN ({placeholders})",
            (observed_at, feed_id, *chunk),
        )


def upsert_price_snapshots(
    connection: sqlite3.Connection,
    snapshots: Iterable[PriceSnapshot],
) -> None:
    """Upsert snapshots and append history inside the caller's transaction."""
    materialized = tuple(
        (
            snapshot.feed_id,
            snapshot.product_id,
            canonicalize_price_amount(snapshot.amount),
            snapshot.formatted,
            snapshot.currency,
            None if snapshot.available is None else int(snapshot.available),
        )
        for snapshot in snapshots
    )
    # History compares against the state before this batch, so the existing
    # rows are read before the upsert runs. The caller owns the transaction.
    existing = _existing_prices_by_feed(connection, materialized)
    connection.executemany(
        "INSERT INTO price_snapshots "
        "(feed_id, product_id, amount, formatted, currency, available) "
        "VALUES (?, ?, ?, ?, ?, ?) "
        "ON CONFLICT(feed_id, product_id) DO UPDATE SET "
        "amount = excluded.amount, formatted = excluded.formatted, "
        "currency = excluded.currency, available = excluded.available, "
        "updated_at = unixepoch() "
        "WHERE price_snapshots.amount <> excluded.amount "
        "OR price_snapshots.formatted <> excluded.formatted "
        "OR price_snapshots.currency <> excluded.currency "
        "OR price_snapshots.available IS NOT excluded.available",
        materialized,
    )
    _append_price_history(connection, materialized, existing)
    _append_availability_history(connection, materialized, existing)
