"""Health summary rendering and Discord reporting: daily and on new failures."""

from __future__ import annotations

import logging
import time
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from threading import Event, Thread
from typing import Final

import requests

from rss2discord.delivery_store import DeliveryStore
from rss2discord.discord.card_spec import (
    CONTAINER_COMPONENT,
    IS_COMPONENTS_V2,
    TEXT_DISPLAY_COMPONENT,
)
from rss2discord.models import HealthRecord

logger = logging.getLogger(__name__)

MAX_SUMMARY_CHARACTERS: Final = 1_900
MAX_PROBLEM_LINES: Final = 12
KNOWN_STATES: Final = frozenset(
    {"healthy", "empty", "stale", "failed", "blocked", "retrying"},
)
STATE_ORDER: Final = {
    "failed": 0,
    "blocked": 1,
    "empty": 2,
    "stale": 3,
    "retrying": 4,
    "healthy": 5,
}
# Public sources fail intermittently. A failed job counts as retrying until it
# fails this many consecutive scans or keeps failing for this long, whichever
# comes first, so long-interval jobs are not hidden for days.
FAILED_ALERT_THRESHOLD: Final = 3
FAILED_ALERT_AFTER_SECONDS: Final = 6 * 3_600
# Between daily summaries, health is checked this often and a summary is sent
# as soon as the set of failed or blocked feeds changes, in either direction.
HEALTH_CHECK_INTERVAL_SECONDS: Final = 900.0
_ALERT_STATES: Final = frozenset({"failed", "blocked"})
# The summary is sent as a Components V2 card whose accent bar shows the
# overall state at a glance: green when all is well, amber when something needs
# a look, red when a feed has failed or is blocked.
HEALTHY_ACCENT_COLOR: Final = 0x3BA55D
ATTENTION_ACCENT_COLOR: Final = 0xFAA61A
FAILING_ACCENT_COLOR: Final = 0xED4245


@dataclass(frozen=True, slots=True)
class HealthSummary:
    """One point-in-time view of feed health and retained state."""

    total_feeds: int
    healthy: int
    empty: int
    stale: int
    failed: int
    blocked: int
    retrying: int
    other: int
    pending_price_notifications: int
    dead_lettered_price_notifications: int
    database_bytes: int
    database_file_bytes: int
    wal_bytes: int
    problems: tuple[HealthRecord, ...]


def build_health_summary(store: DeliveryStore, database_path: Path) -> HealthSummary:
    by_feed: dict[str, list[HealthRecord]] = {}
    for record in store.list_health():
        by_feed.setdefault(record.feed_id, []).append(record)
    worst_records = tuple(
        min(
            records,
            key=lambda record: (
                _summary_severity(record),
                record.job_kind,
            ),
        )
        for records in by_feed.values()
    )
    counts = Counter(_summary_state(record) for record in worst_records)
    problems = tuple(
        sorted(
            (
                record
                for record in worst_records
                if _summary_state(record) not in {"healthy", "retrying"}
            ),
            key=lambda record: (
                _summary_severity(record),
                record.feed_id,
                record.job_kind,
            ),
        ),
    )
    return HealthSummary(
        total_feeds=len(by_feed),
        healthy=counts.get("healthy", 0),
        empty=counts.get("empty", 0),
        stale=counts.get("stale", 0),
        failed=counts.get("failed", 0),
        blocked=counts.get("blocked", 0),
        retrying=counts.get("retrying", 0),
        other=sum(
            count for state, count in counts.items() if state not in KNOWN_STATES
        ),
        pending_price_notifications=store.count_pending_price_notifications_total(),
        dead_lettered_price_notifications=(
            store.count_dead_lettered_price_notifications_total()
        ),
        database_bytes=_database_bytes(database_path),
        database_file_bytes=_file_bytes(database_path),
        wal_bytes=_file_bytes(Path(f"{database_path}-wal")),
        problems=problems,
    )


def _is_routine_empty(record: HealthRecord) -> bool:
    """Report a quiet ordinary scan as healthy once the feed has produced items.

    A successful scan with no new entries is normal for a low-churn feed. Only
    empty results that have never produced anything, and empty price monitors,
    need operator attention.
    """
    return (
        record.state == "empty"
        and record.job_kind == "ordinary"
        and record.total_nonempty > 0
    )


def _is_transient_failure(record: HealthRecord) -> bool:
    """Treat a failure as retrying until it repeats or persists."""
    if (
        record.state != "failed"
        or record.consecutive_failures >= FAILED_ALERT_THRESHOLD
    ):
        return False
    if record.attempted_at is None or record.transition_at is None:
        return True
    return record.attempted_at - record.transition_at < FAILED_ALERT_AFTER_SECONDS


def _summary_state(record: HealthRecord) -> str:
    if _is_routine_empty(record):
        return "healthy"
    if _is_transient_failure(record):
        return "retrying"
    return record.state


def _summary_severity(record: HealthRecord) -> int:
    return STATE_ORDER.get(_summary_state(record), 3)


def format_health_summary(summary: HealthSummary) -> str:
    state_line = (
        f"{summary.total_feeds} feeds: {summary.healthy} healthy, "
        f"{summary.empty} empty, {summary.stale} stale, "
        f"{summary.failed} failed, {summary.blocked} blocked"
    )
    if summary.retrying:
        state_line += f", {summary.retrying} retrying"
    if summary.other:
        state_line += f", {summary.other} other"
    database_line = f"Database: {_format_bytes(summary.database_file_bytes)}"
    if summary.wal_bytes:
        database_line += f" (WAL {_format_bytes(summary.wal_bytes)})"
    lines = [
        "**rss2discord health**",
        state_line,
        f"Pending price notifications: {summary.pending_price_notifications}",
    ]
    if summary.dead_lettered_price_notifications:
        lines.append(
            "Dead-lettered price notifications: "
            f"{summary.dead_lettered_price_notifications}",
        )
    lines.append(database_line)
    if summary.problems:
        lines.append("")
        lines.extend(
            _format_problem(record) for record in summary.problems[:MAX_PROBLEM_LINES]
        )
        remaining = len(summary.problems) - MAX_PROBLEM_LINES
        if remaining > 0:
            lines.append(f"… and {remaining} more")
    else:
        lines.extend(("", "All feeds healthy."))
    return "\n".join(lines)[:MAX_SUMMARY_CHARACTERS]


def health_accent_color(summary: HealthSummary) -> int:
    """Return the card colour for the summary's worst state."""
    if summary.failed or summary.blocked:
        return FAILING_ACCENT_COLOR
    if summary.problems:
        return ATTENTION_ACCENT_COLOR
    return HEALTHY_ACCENT_COLOR


def build_health_payload(summary: HealthSummary) -> dict[str, object]:
    """Return the webhook payload: the summary text in one coloured card."""
    return {
        "allowed_mentions": {"parse": []},
        "components": [
            {
                "accent_color": health_accent_color(summary),
                "components": [
                    {
                        "content": format_health_summary(summary),
                        "type": TEXT_DISPLAY_COMPONENT,
                    },
                ],
                "type": CONTAINER_COMPONENT,
            },
        ],
        "flags": IS_COMPONENTS_V2,
    }


def _format_problem(record: HealthRecord) -> str:
    cause = f" ({record.cause})" if record.cause else ""
    attempted = (
        "never"
        if record.attempted_at is None
        else datetime.fromtimestamp(record.attempted_at, UTC).strftime(
            "%Y-%m-%d %H:%M UTC",
        )
    )
    return (
        f"- `{record.feed_id}` {record.job_kind} **{record.state}**{cause} "
        f"— {attempted}"
    )


def _format_bytes(value: int) -> str:
    if value < 1024:
        return f"{value} B"
    if value < 1024 * 1024:
        return f"{value / 1024:.1f} KB"
    return f"{value / (1024 * 1024):.1f} MB"


def _database_bytes(database_path: Path) -> int:
    return sum(
        _file_bytes(Path(f"{database_path}{suffix}")) for suffix in ("", "-wal", "-shm")
    )


def _file_bytes(path: Path) -> int:
    try:
        return path.stat().st_size
    except FileNotFoundError:
        return 0


def alert_key(summary: HealthSummary) -> frozenset[tuple[str, str, str]]:
    """Identify the failures a summary reports, to notice when they change."""
    return frozenset(
        (record.feed_id, record.job_kind, record.state)
        for record in summary.problems
        if record.state in _ALERT_STATES
    )


class HealthSummaryReporter:
    """Send a startup summary, repeat it on an interval, and on new failures."""

    def __init__(
        self,
        *,
        webhook: str,
        database_path: Path,
        interval: float,
        sender: Callable[[dict[str, object]], bool] | None = None,
    ) -> None:
        if interval <= 0:
            raise ValueError("Health summary interval must be positive")
        self._webhook = webhook
        self._database_path = database_path
        self._interval = interval
        self._sender = sender or self._post
        self._stop = Event()
        self._thread: Thread | None = None

    def start(self) -> None:
        if self._thread is not None and self._thread.is_alive():
            return
        self._thread = Thread(
            target=self._run,
            name="health-summary",
            daemon=False,
        )
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join()

    def send_now(self) -> bool:
        return self._sender(build_health_payload(self._summary()))

    def _summary(self) -> HealthSummary:
        with DeliveryStore(self._database_path, read_only=True) as store:
            return build_health_summary(store, self._database_path)

    def _run(self) -> None:
        check_interval = min(HEALTH_CHECK_INTERVAL_SECONDS, self._interval)
        sent_key = self._check(None, force=True)
        next_summary = time.monotonic() + self._interval
        # Wake for whichever comes first, the next check or the next summary.
        while not self._stop.wait(
            max(0.0, min(check_interval, next_summary - time.monotonic())),
        ):
            due = time.monotonic() >= next_summary
            sent_key = self._check(sent_key, force=due)
            if due:
                next_summary += self._interval

    def _check(
        self,
        sent_key: frozenset[tuple[str, str, str]] | None,
        *,
        force: bool,
    ) -> frozenset[tuple[str, str, str]] | None:
        """Send when due or when failures changed; return what was last sent."""
        try:
            summary = self._summary()
            key = alert_key(summary)
            if not force and key == sent_key:
                return sent_key
            if self._sender(build_health_payload(summary)):
                return key
        except Exception as error:  # noqa: RUF100  # noqa: BROAD_EXCEPT_OK
            logger.log(
                logging.ERROR,
                "Health summary failed (%s)",
                type(error).__name__,
            )
        # A failed send is retried at the next check.
        return None

    def _post(self, payload: dict[str, object]) -> bool:
        response = requests.post(
            self._webhook,
            # Webhooks not owned by an application drop components without it.
            params={"with_components": "true"},
            json=payload,
            timeout=15,
        )
        if not response.ok:
            logger.warning(
                "Health summary webhook rejected (HTTP %d)",
                response.status_code,
            )
            return False
        return True
