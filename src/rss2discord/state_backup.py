"""Rotating online backups of the state database."""

import logging
import re
import sqlite3
from collections.abc import Callable
from contextlib import closing
from datetime import UTC, datetime
from pathlib import Path
from threading import Event, Thread
from typing import Final

logger = logging.getLogger(__name__)

STATE_BACKUP_DIRECTORY: Final = "auto-backups"
DEFAULT_STATE_BACKUP_INTERVAL_SECONDS: Final = 86_400.0
_TIMESTAMP_FORMAT: Final = "%Y%m%dT%H%M%SZ"


def backup_directory(database_path: Path) -> Path:
    """Return the directory that holds automatic backups for a database."""
    return database_path.parent / STATE_BACKUP_DIRECTORY


def backup_state(
    database_path: Path,
    *,
    keep: int,
    now: Callable[[], datetime] = lambda: datetime.now(UTC),
) -> Path | None:
    """Copy the live database to a timestamped file and prune older copies.

    The newest copy of each of the last ``keep`` days with a backup is kept, so
    a day with many restarts does not push out the earlier days.

    The copy uses SQLite's online backup API, so it is consistent while the
    writer keeps running. Failures are logged and never stop the caller.
    """
    if keep <= 0 or not database_path.exists():
        return None
    directory = backup_directory(database_path)
    target = directory / f"{database_path.stem}-{now().strftime(_TIMESTAMP_FORMAT)}.db"
    partial = target.with_name(f"{target.name}.partial")
    try:
        directory.mkdir(parents=True, exist_ok=True)
        _remove_interrupted_backups(directory, database_path.stem)
        source_uri = database_path.resolve().as_uri() + "?mode=ro"
        with (
            closing(sqlite3.connect(source_uri, uri=True)) as source,
            closing(sqlite3.connect(partial)) as destination,
        ):
            source.execute("PRAGMA busy_timeout = 5000")
            source.backup(destination)
            # The copy inherits WAL mode; switch it to a rollback journal so
            # each backup is one self-contained file without -wal/-shm files.
            destination.execute("PRAGMA journal_mode = DELETE")
        partial.replace(target)
    except (OSError, sqlite3.Error) as error:
        logger.log(
            logging.ERROR,
            "State backup failed (%s)",
            type(error).__name__,
        )
        try:
            partial.unlink(missing_ok=True)
        except OSError as cleanup_error:
            del cleanup_error
        return None
    removed = _prune_backups(directory, database_path.stem, keep)
    logger.info(
        "State backup written: %s (%d bytes, removed %d old backups)",
        target.name,
        target.stat().st_size,
        removed,
    )
    return target


def _remove_interrupted_backups(directory: Path, stem: str) -> None:
    """Delete partial copies left behind when the process stopped mid-backup."""
    pattern = re.compile(
        rf"{re.escape(stem)}-\d{{8}}T\d{{6}}Z\.db\.partial(-wal|-shm|-journal)?",
    )
    for path in list(directory.iterdir()):
        if not pattern.fullmatch(path.name):
            continue
        try:
            path.unlink(missing_ok=True)
        except OSError as error:
            logger.warning(
                "Could not remove interrupted state backup %s (%s)",
                path.name,
                type(error).__name__,
            )


def _prune_backups(directory: Path, stem: str, keep: int) -> int:
    pattern = re.compile(rf"{re.escape(stem)}-\d{{8}}T\d{{6}}Z\.db")
    backups = sorted(
        path for path in directory.iterdir() if pattern.fullmatch(path.name)
    )
    # Names sort by time, so the last copy seen for a day is its newest.
    newest_by_day = {path.name[: len(stem) + 9]: path for path in backups}
    kept = set(list(newest_by_day.values())[-keep:])
    removed = 0
    for path in backups:
        if path in kept:
            continue
        try:
            for sidecar in ("-wal", "-shm", "-journal"):
                path.with_name(f"{path.name}{sidecar}").unlink(missing_ok=True)
            path.unlink()
        except OSError as error:
            logger.warning(
                "Could not remove old state backup %s (%s)",
                path.name,
                type(error).__name__,
            )
            continue
        removed += 1
    return removed


class StateBackupReporter:
    """Back up the state database on an interval while the process runs."""

    def __init__(
        self,
        *,
        database_path: Path,
        keep: int,
        interval: float = DEFAULT_STATE_BACKUP_INTERVAL_SECONDS,
    ) -> None:
        if keep < 0:
            raise ValueError("keep must be non-negative")
        if interval <= 0:
            raise ValueError("backup interval must be positive")
        self._database_path = database_path
        self._keep = keep
        self._interval = interval
        self._stop = Event()
        self._thread: Thread | None = None

    def start(self) -> None:
        if self._keep <= 0:
            return
        if self._thread is not None and self._thread.is_alive():
            return
        self._thread = Thread(target=self._run, name="state-backup", daemon=False)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join()

    def _run(self) -> None:
        while not self._stop.wait(self._interval):
            backup_state(self._database_path, keep=self._keep)
