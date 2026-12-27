"""Bounded price history and multi-window price-range queries for alerts."""

from __future__ import annotations

import sqlite3
import time
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation

from rss2discord.defaults import (
    PRICE_HISTORY_WINDOW_DAYS,
    PRICE_HISTORY_WINDOWS,
    RESTOCK_HISTORY_WINDOW_DAYS,
    USUAL_PRICE_WINDOW_DAYS,
)
from rss2discord.models import PriceHistoryContext, PriceHistoryWindow, PriceSnapshot

_HISTORY_CHUNK_SIZE = 400
# Deal names are read back for a day; keep a week for inspection.
_DEAL_TITLE_RETENTION_SECONDS = 7 * 86_400
_SECONDS_PER_DAY = 86_400


@dataclass(frozen=True, slots=True)
class _HistoryRow:
    amount: Decimal
    formatted: str
    currency: str
    observed_at: int


@dataclass(frozen=True, slots=True)
class _Range:
    low: Decimal
    low_formatted: str
    high: Decimal
    high_formatted: str
    is_low: bool
    low_observed_at: int | None = None


@dataclass(frozen=True, slots=True)
class _ExtremeRow:
    first_observed_at: int
    low_amount: Decimal
    low_formatted: str
    low_observed_at: int
    high_amount: Decimal
    high_formatted: str


@dataclass(frozen=True, slots=True)
class _AvailabilityRow:
    available: bool
    observed_at: int


def _chunks(values: tuple[str, ...], size: int) -> Iterable[tuple[str, ...]]:
    for start in range(0, len(values), size):
        yield values[start : start + size]


def _range_for(
    observation: PriceSnapshot,
    rows: Sequence[_HistoryRow],
    window_start: int,
) -> _Range | None:
    """Compute the window range for one observation from its history rows.

    Rows recorded for the observation itself are ignored inside the window so a
    product first seen moments ago gets no range; an older row is still kept as
    the in-effect price at the window start.
    """
    currency_rows = [row for row in rows if row.currency == observation.currency]
    in_window = [
        row
        for row in currency_rows
        if row.observed_at >= window_start
        and (row.amount, row.formatted) != (observation.amount, observation.formatted)
    ]
    before = [row for row in currency_rows if row.observed_at < window_start]
    baseline = max(before, key=lambda row: row.observed_at) if before else None
    candidates = [*(in_window), *([baseline] if baseline is not None else [])]
    if not candidates:
        return None
    low_row = min(candidates, key=lambda row: row.amount)
    low_amount, low_formatted = low_row.amount, low_row.formatted
    low_observed_at: int | None = low_row.observed_at
    high_amount, high_formatted = max(
        ((row.amount, row.formatted) for row in candidates),
        key=lambda candidate: candidate[0],
    )
    # The current observation participates in the range, so a new low is
    # recognised even when the history has no matching row yet. It also owns
    # the formatted text whenever it supplies an extreme.
    if observation.amount <= low_amount:
        low_amount, low_formatted = observation.amount, observation.formatted
        low_observed_at = None
    if observation.amount >= high_amount:
        high_amount, high_formatted = observation.amount, observation.formatted
    return _Range(
        low=low_amount,
        low_formatted=low_formatted,
        high=high_amount,
        high_formatted=high_formatted,
        is_low=observation.amount <= low_amount,
        low_observed_at=low_observed_at,
    )


def _last_cheap_at(
    observation: PriceSnapshot,
    rows: Sequence[_HistoryRow],
    now: int,
) -> int | None:
    """Return the latest prior observation at or below the current price."""
    candidates = [
        row
        for row in rows
        if row.currency == observation.currency
        and row.amount <= observation.amount
        and not (row.amount == observation.amount and row.observed_at >= now - 60)
    ]
    if not candidates:
        return None
    return max(row.observed_at for row in candidates)


@dataclass(frozen=True, slots=True)
class _DealHistory:
    usual: _HistoryRow | None
    is_new_low: bool


def _deal_history(
    observation: PriceSnapshot,
    rows: Sequence[_HistoryRow],
    extreme: _ExtremeRow | None,
    now: int,
) -> _DealHistory:
    """Judge a drop against the history before its current run of prices.

    Trailing rows at the current amount belong to the drop being judged (a
    bulk scan records them before its outbox is delivered), so they and their
    time are left out of both answers.
    """
    earlier = sorted(
        (row for row in rows if row.currency == observation.currency),
        key=lambda row: row.observed_at,
    )
    run_start = now
    while earlier and earlier[-1].amount == observation.amount:
        run_start = earlier.pop().observed_at
    if not earlier:
        return _DealHistory(usual=None, is_new_low=False)
    # Pruned rows survive only in the extremes summary; its low counts when it
    # was set before this run rather than by the run itself.
    previous_low = min(row.amount for row in earlier)
    if extreme is not None and extreme.low_observed_at < run_start:
        previous_low = min(previous_low, extreme.low_amount)
    return _DealHistory(
        usual=_usual_price(earlier, run_start),
        is_new_low=previous_low > observation.amount,
    )


def _usual_price(
    earlier: Sequence[_HistoryRow],
    end: int,
) -> _HistoryRow | None:
    """Return the price in effect for most of the window before ``end``.

    Each row's price lasts until the next row, so a short flash sale weighs
    less than a price that held for weeks.
    """
    start = end - USUAL_PRICE_WINDOW_DAYS * _SECONDS_PER_DAY
    weighted: list[tuple[_HistoryRow, int]] = []
    for index, row in enumerate(earlier):
        until = earlier[index + 1].observed_at if index + 1 < len(earlier) else end
        duration = min(until, end) - max(row.observed_at, start)
        if duration > 0:
            weighted.append((row, duration))
    if not weighted:
        return None
    weighted.sort(key=lambda item: item[0].amount)
    half = sum(duration for _, duration in weighted) / 2
    elapsed = 0
    for row, duration in weighted:
        elapsed += duration
        if elapsed >= half:
            return row
    return weighted[-1][0]


def _restock_context(
    observation: PriceSnapshot,
    rows: Sequence[_AvailabilityRow],
    now: int,
) -> tuple[int | None, int | None]:
    """Return the outage that just ended and the count of prior restocks."""
    if observation.available is not True or not rows:
        return None, None
    ordered = sorted(rows, key=lambda row: row.observed_at)
    outage_seconds, recovery = _outage_context(ordered, now)
    return outage_seconds, _prior_restock_count(ordered, recovery, now)


def _outage_context(
    rows: Sequence[_AvailabilityRow],
    now: int,
) -> tuple[int | None, _AvailabilityRow | None]:
    """Return the most recent outage length and the row that ended it."""
    out_of_stock = [row for row in rows if not row.available]
    if not out_of_stock:
        return None, None
    last_outage = out_of_stock[-1]
    recovery = next(
        (
            row
            for row in rows
            if row.observed_at > last_outage.observed_at and row.available
        ),
        None,
    )
    ended_at = now if recovery is None else recovery.observed_at
    return max(0, ended_at - last_outage.observed_at) or None, recovery


def _prior_restock_count(
    rows: Sequence[_AvailabilityRow],
    recovery: _AvailabilityRow | None,
    now: int,
) -> int | None:
    """Count restocks before the one this card reports, inside the window."""
    cutoff = now - RESTOCK_HISTORY_WINDOW_DAYS * _SECONDS_PER_DAY
    count = 0
    previous: _AvailabilityRow | None = None
    for row in rows:
        # The recovery that ends this outage is the transition this card is
        # reporting; it is not a prior restock even when the scan persisted it
        # before the message was built.
        if (
            previous is not None
            and not previous.available
            and row.available
            and (recovery is None or row.observed_at != recovery.observed_at)
            and row.observed_at >= cutoff
        ):
            count += 1
        previous = row
    return count or None


def _window(
    days: int | None,
    label: str,
    price_range: _Range,
) -> PriceHistoryWindow:
    return PriceHistoryWindow(
        days=days,
        label=label,
        low=price_range.low_formatted,
        high=price_range.high_formatted,
        is_low=price_range.is_low,
        low_observed_at=price_range.low_observed_at,
    )


def _all_time_window(
    observation: PriceSnapshot,
    rows: Sequence[_HistoryRow],
    extreme: _ExtremeRow | None,
    now: int,
) -> PriceHistoryWindow | None:
    """Use the durable summary when present, otherwise the retained rows."""
    if extreme is None:
        price_range = _range_for(observation, rows, 0)
        if price_range is None:
            return None
        window = _window(None, "all-time", price_range)
        if price_range.is_low:
            return PriceHistoryWindow(
                days=None,
                label="all-time",
                low=window.low,
                high=window.high,
                is_low=True,
                low_observed_at=now,
            )
        return window
    low_amount = extreme.low_amount
    low_formatted = extreme.low_formatted
    low_observed_at = extreme.low_observed_at
    high_amount = extreme.high_amount
    high_formatted = extreme.high_formatted
    if observation.amount <= low_amount:
        low_amount, low_formatted = observation.amount, observation.formatted
        low_observed_at = now
    if observation.amount >= high_amount:
        high_amount, high_formatted = observation.amount, observation.formatted
    return PriceHistoryWindow(
        days=None,
        label="all-time",
        low=low_formatted,
        high=high_formatted,
        is_low=observation.amount <= extreme.low_amount,
        low_observed_at=low_observed_at,
    )


class PriceHistoryRepository:
    """Query append-only price history; every method is read-only."""

    def __init__(self, connection: sqlite3.Connection) -> None:
        self._connection = connection

    def load_price_history_context(
        self,
        feed_id: str,
        observations: Mapping[str, PriceSnapshot],
        *,
        window_days: int = PRICE_HISTORY_WINDOW_DAYS,
        now: int | None = None,
    ) -> Mapping[str, PriceHistoryContext]:
        """Return a range per product that has history besides this observation."""
        if not observations:
            return {}
        effective_now = int(time.time()) if now is None else now
        window_start = effective_now - window_days * _SECONDS_PER_DAY
        contexts: dict[str, PriceHistoryContext] = {}
        for chunk in _chunks(tuple(observations), _HISTORY_CHUNK_SIZE):
            rows_by_product = self._rows_by_product(feed_id, chunk, effective_now)
            extremes = self._extremes_by_product(feed_id, chunk)
            deal_posts = self._deal_posts_by_product(feed_id, chunk)
            availability_by_product = self._availability_by_product(
                feed_id,
                tuple(
                    product_id
                    for product_id in chunk
                    if observations[product_id].available is True
                ),
                effective_now,
            )
            for product_id in chunk:
                observation = observations[product_id]
                rows = rows_by_product.get(product_id, ())
                extreme = extremes.get((product_id, observation.currency))
                if not rows:
                    continue
                price_range = _range_for(
                    observation,
                    rows,
                    window_start,
                )
                if price_range is None:
                    continue
                currency_rows = [
                    row for row in rows if row.currency == observation.currency
                ]
                first_observed_at = min(row.observed_at for row in currency_rows)
                if extreme is not None:
                    first_observed_at = min(
                        first_observed_at,
                        extreme.first_observed_at,
                    )
                tracked_days = max(
                    0,
                    (effective_now - first_observed_at) // _SECONDS_PER_DAY,
                )
                windows = [
                    _window(window_days, f"{window_days}-day", price_range),
                ]
                for days, label in PRICE_HISTORY_WINDOWS[1:]:
                    if days is None or tracked_days < days:
                        continue
                    window_range = _range_for(
                        observation,
                        rows,
                        effective_now - days * _SECONDS_PER_DAY,
                    )
                    if window_range is not None:
                        windows.append(_window(days, label, window_range))
                all_time = _all_time_window(
                    observation,
                    rows,
                    extreme,
                    effective_now,
                )
                if all_time is not None:
                    windows.append(all_time)
                deal_history = _deal_history(
                    observation,
                    currency_rows,
                    extreme,
                    effective_now,
                )
                usual = deal_history.usual
                outage_seconds, restock_count = _restock_context(
                    observation,
                    availability_by_product.get(product_id, ()),
                    effective_now,
                )
                contexts[product_id] = PriceHistoryContext(
                    low=price_range.low,
                    low_formatted=price_range.low_formatted,
                    high=price_range.high,
                    high_formatted=price_range.high_formatted,
                    is_low=price_range.is_low,
                    windows=tuple(windows),
                    last_cheap_at=_last_cheap_at(
                        observation,
                        currency_rows,
                        effective_now,
                    ),
                    restock_outage_seconds=outage_seconds,
                    restock_count_90d=restock_count,
                    usual_amount=None if usual is None else usual.amount,
                    usual_formatted=None if usual is None else usual.formatted,
                    tracked_days=tracked_days,
                    is_new_low=deal_history.is_new_low,
                    last_deal_amount=deal_posts.get(
                        (product_id, observation.currency),
                    ),
                )
        return contexts

    def _availability_by_product(
        self,
        feed_id: str,
        product_ids: tuple[str, ...],
        now: int,
    ) -> dict[str, tuple[_AvailabilityRow, ...]]:
        if not product_ids:
            return {}
        placeholders = ", ".join("?" for _ in product_ids)
        rows = self._connection.execute(
            "SELECT product_id, available, observed_at "  # noqa: S608
            "FROM availability_history WHERE feed_id = ? "
            f"AND product_id IN ({placeholders}) AND observed_at <= ? "
            "ORDER BY product_id, observed_at",
            (feed_id, *product_ids, now),
        )
        grouped: dict[str, list[_AvailabilityRow]] = {}
        for product_id, available, observed_at in rows:
            try:
                row = _AvailabilityRow(
                    available=bool(int(str(available))),
                    observed_at=int(str(observed_at)),
                )
            except TypeError, ValueError:
                continue
            grouped.setdefault(str(product_id), []).append(row)
        return {
            product_id: tuple(product_rows)
            for product_id, product_rows in grouped.items()
        }

    def load_price_steps(
        self,
        feed_id: str,
        product_ids: Iterable[str],
        *,
        since: int,
    ) -> Mapping[str, tuple[PriceSnapshot, ...]]:
        """Return each product's prices since a time, led by the one before it."""
        steps: dict[str, tuple[PriceSnapshot, ...]] = {}
        for chunk in _chunks(tuple(product_ids), _HISTORY_CHUNK_SIZE):
            rows_by_product = self._rows_by_product(feed_id, chunk, int(time.time()))
            for product_id, rows in rows_by_product.items():
                ordered = sorted(rows, key=lambda row: row.observed_at)
                older = sum(row.observed_at < since for row in ordered)
                steps[product_id] = tuple(
                    PriceSnapshot(
                        feed_id,
                        product_id,
                        row.amount,
                        row.formatted,
                        row.currency,
                    )
                    for row in ordered[max(0, older - 1) :]
                )
        return steps

    def record_deal_post(self, snapshot: PriceSnapshot, posted_at: int) -> None:
        """Remember the price a product was last posted at as a deal."""
        with self._connection:
            self._connection.execute(
                "INSERT INTO price_deal_posts "
                "(feed_id, product_id, currency, amount, posted_at) "
                "VALUES (?, ?, ?, ?, ?) "
                "ON CONFLICT (feed_id, product_id, currency) DO UPDATE SET "
                "amount = excluded.amount, posted_at = excluded.posted_at",
                (
                    snapshot.feed_id,
                    snapshot.product_id,
                    snapshot.currency,
                    str(snapshot.amount),
                    posted_at,
                ),
            )

    def record_deal_title(
        self,
        title_key: str,
        snapshot: PriceSnapshot,
        posted_at: int,
    ) -> None:
        """Remember a posted deal by product name, forgetting week-old ones."""
        with self._connection:
            self._connection.execute(
                "DELETE FROM price_deal_titles WHERE posted_at < ?",
                (posted_at - _DEAL_TITLE_RETENTION_SECONDS,),
            )
            self._connection.execute(
                "INSERT INTO price_deal_titles (title_key, currency, amount, posted_at) "
                "VALUES (?, ?, ?, ?) ON CONFLICT (title_key, currency) DO UPDATE SET "
                "amount = excluded.amount, posted_at = excluded.posted_at",
                (title_key, snapshot.currency, str(snapshot.amount), posted_at),
            )

    def recent_deal_title(
        self,
        title_key: str,
        currency: str,
        *,
        since: int,
    ) -> Decimal | None:
        """Return the price a same-named deal was posted at since ``since``."""
        row = self._connection.execute(
            "SELECT amount FROM price_deal_titles "
            "WHERE title_key = ? AND currency = ? AND posted_at >= ?",
            (title_key, currency, since),
        ).fetchone()
        if row is None:
            return None
        try:
            return Decimal(str(row[0]))
        except InvalidOperation:
            return None

    def _deal_posts_by_product(
        self,
        feed_id: str,
        product_ids: tuple[str, ...],
    ) -> dict[tuple[str, str], Decimal]:
        placeholders = ", ".join("?" for _ in product_ids)
        rows = self._connection.execute(
            "SELECT product_id, currency, amount FROM price_deal_posts "  # noqa: S608
            f"WHERE feed_id = ? AND product_id IN ({placeholders})",
            (feed_id, *product_ids),
        )
        result: dict[tuple[str, str], Decimal] = {}
        for product_id, currency, amount in rows:
            try:
                result[str(product_id), str(currency)] = Decimal(str(amount))
            except InvalidOperation:
                continue
        return result

    def _extremes_by_product(
        self,
        feed_id: str,
        product_ids: tuple[str, ...],
    ) -> dict[tuple[str, str], _ExtremeRow]:
        placeholders = ", ".join("?" for _ in product_ids)
        rows = self._connection.execute(
            "SELECT product_id, currency, first_observed_at, low_amount, "  # noqa: S608
            "low_formatted, low_observed_at, high_amount, high_formatted "
            "FROM price_extremes WHERE feed_id = ? "
            f"AND product_id IN ({placeholders})",
            (feed_id, *product_ids),
        )
        result: dict[tuple[str, str], _ExtremeRow] = {}
        for (
            product_id,
            currency,
            first_observed_at,
            low_amount,
            low_formatted,
            low_observed_at,
            high_amount,
            high_formatted,
        ) in rows:
            try:
                extreme = _ExtremeRow(
                    first_observed_at=int(str(first_observed_at)),
                    low_amount=Decimal(str(low_amount)),
                    low_formatted=str(low_formatted),
                    low_observed_at=int(str(low_observed_at)),
                    high_amount=Decimal(str(high_amount)),
                    high_formatted=str(high_formatted),
                )
            except InvalidOperation, TypeError, ValueError:
                continue
            result[(str(product_id), str(currency))] = extreme
        return result

    def _rows_by_product(
        self,
        feed_id: str,
        product_ids: tuple[str, ...],
        now: int,
    ) -> dict[str, tuple[_HistoryRow, ...]]:
        placeholders = ", ".join("?" for _ in product_ids)
        rows = self._connection.execute(
            "SELECT product_id, amount, formatted, currency, observed_at "  # noqa: S608
            "FROM price_history WHERE feed_id = ? "
            f"AND product_id IN ({placeholders})",
            (feed_id, *product_ids),
        )
        grouped: dict[str, list[_HistoryRow]] = {}
        for product_id, amount, formatted, currency, observed_at in rows:
            row = _parse_row(amount, formatted, currency, observed_at)
            if row is None or row.observed_at > now:
                continue
            grouped.setdefault(str(product_id), []).append(row)
        return {
            product_id: tuple(product_rows)
            for product_id, product_rows in grouped.items()
        }


def _parse_row(
    amount: object,
    formatted: object,
    currency: object,
    observed_at: object,
) -> _HistoryRow | None:
    try:
        parsed_amount = Decimal(str(amount))
        parsed_observed_at = int(str(observed_at))
    except InvalidOperation, TypeError, ValueError:
        return None
    return _HistoryRow(
        amount=parsed_amount,
        formatted=str(formatted),
        currency=str(currency),
        observed_at=parsed_observed_at,
    )
