"""Persist and report feed health and same-origin cooldowns."""

import logging
import sqlite3
import traceback
from pathlib import Path
from typing import Final, Literal
from urllib.parse import urlsplit

from rss2discord.configuration import FeedConfig
from rss2discord.delivery_store import DeliveryStore
from rss2discord.fetch_errors import FeedFetchError, safe_error_cause
from rss2discord.models import HealthUpdate

logger = logging.getLogger("rss2discord.price_runtime")

# Enough frames to see the parser line and the adapter call that reached it.
MAX_ERROR_FRAMES: Final = 4


def _origin(url: str) -> tuple[str, str | None, int | None] | None:
    try:
        parts = urlsplit(url)
        origin = (
            parts.scheme,
            parts.hostname,
            parts.port or (443 if parts.scheme == "https" else 80),
        )
    except ValueError:
        return None
    return origin


def feed_is_blocked(
    feed: FeedConfig,
    feeds: tuple[FeedConfig, ...],
    store: DeliveryStore,
    now: int,
) -> bool:
    """Persisted feed cooldowns also cover configured peers on the same origin."""
    return any(
        (store.get_blocked_until(feed_id) or 0) > now
        for feed_id in cooldown_peer_ids(feed, feeds)
    )


def cooldown_peer_ids(
    feed: FeedConfig,
    feeds: tuple[FeedConfig, ...],
) -> tuple[str, ...]:
    origin = _origin(feed.url)
    # Bounded by the configured feeds; only IDs cross into worker dependencies.
    return tuple(
        dict.fromkeys(
            (
                feed.id,
                *(
                    peer.id
                    for peer in feeds
                    if origin is not None and _origin(peer.url) == origin
                ),
            ),
        ),
    )


def record_runtime_health(store: DeliveryStore, update: HealthUpdate) -> bool:
    """Only transitions/reminders log; diagnostic payloads contain no URLs.

    Return whether anything was logged, so callers can add detail to the
    same throttled log entry.
    """
    try:
        notice = store.record_health(update, reminder_seconds=21600)
    except sqlite3.Error as error:
        logger.log(
            logging.ERROR,
            "Health persistence failed for feed %s (%s)",
            update.feed_id,
            type(error).__name__,
        )
        return True
    if not notice.should_log:
        return False
    if update.state in {"failed", "blocked"}:
        level = logging.ERROR
    elif update.state == "stale":
        level = logging.WARNING
    else:
        level = logging.INFO
    logger.log(
        level,
        "Feed %s %s health=%s cause=%s recovered=%s",
        update.feed_id,
        update.job_kind,
        update.state,
        update.cause,
        notice.recovered,
    )
    return True


def error_location(error: BaseException) -> str:
    """Name where an error was raised, innermost frame first."""
    frames = traceback.extract_tb(error.__traceback__)[-MAX_ERROR_FRAMES:]
    return (
        " <- ".join(
            f"{Path(frame.filename).name}:{frame.lineno} {frame.name}"
            for frame in reversed(frames)
        )
        or "unknown"
    )


def record_fetch_failure(
    store: DeliveryStore,
    feed_id: str,
    job_kind: Literal["ordinary", "price"],
    error: Exception,
    attempted_at: int,
    *,
    duration_ms: int,
) -> None:
    cause = safe_error_cause(error)
    blocked = isinstance(error, FeedFetchError) and (
        error.cause_type in {"BotChallenge", "AccessChallenge"}
        or error.status_code == 403
    )
    logged = record_runtime_health(
        store,
        HealthUpdate(
            feed_id=feed_id,
            job_kind=job_kind,
            state="blocked" if blocked else "failed",
            cause=cause,
            attempted_at=attempted_at,
            success=False,
            nonempty=False,
            item_count=0,
            duration_ms=duration_ms,
            scheduler_lag_ms=0,
        ),
    )
    if logged and not isinstance(error, FeedFetchError):
        # Fetch errors are expected and named by their cause; anything else is
        # a bug in a parser or adapter. Its message may quote a secret URL, so
        # only the code locations are logged, as often as the health line.
        logger.error(
            "Unexpected %s in %s job for feed %s at %s",
            cause,
            job_kind,
            feed_id,
            error_location(error),
        )
