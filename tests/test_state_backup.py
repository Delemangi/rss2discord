"""Rotating state database backups."""

import logging
import sqlite3
from contextlib import closing
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from rss2discord.configuration import AppConfig
from rss2discord.delivery_store import DeliveryStore
from rss2discord.state_backup import (
    StateBackupReporter,
    backup_directory,
    backup_state,
)

START = datetime(2026, 12, 13, 1, 2, 3, tzinfo=UTC)


class StepClock:
    def __init__(self) -> None:
        self.now = START

    def __call__(self) -> datetime:
        current = self.now
        self.now += timedelta(hours=1)
        return current


def _seed(database: Path) -> None:
    with DeliveryStore(database) as store:
        store._connection.execute(
            "INSERT INTO delivered_entries (feed_id, entry_id, delivered_at) "
            "VALUES ('feed', 'entry', 1)",
        )
        store._connection.commit()


def _delivered_rows(database: Path) -> list[tuple[str, str]]:
    with closing(sqlite3.connect(database)) as connection:
        return connection.execute(
            "SELECT feed_id, entry_id FROM delivered_entries",
        ).fetchall()


def test_backup_copies_the_live_database_while_the_writer_is_open(
    tmp_path: Path,
) -> None:
    # Given
    database = tmp_path / "state.db"
    _seed(database)

    # When - the writer keeps its connection open during the backup
    with DeliveryStore(database):
        target = backup_state(database, keep=3, now=lambda: START)

    # Then
    assert target == backup_directory(database) / "state-20261213T010203Z.db"
    assert not list(backup_directory(database).glob("*.partial"))
    assert sorted(path.name for path in backup_directory(database).iterdir()) == [
        target.name,
    ]
    with closing(sqlite3.connect(target)) as connection:
        assert connection.execute("PRAGMA journal_mode").fetchone() == ("delete",)
    assert _delivered_rows(target) == [("feed", "entry")]


def test_backup_keeps_the_newest_copy_of_each_day_and_ignores_other_files(
    tmp_path: Path,
) -> None:
    # Given
    database = tmp_path / "state.db"
    _seed(database)
    directory = backup_directory(database)
    directory.mkdir()
    unrelated = directory / "manual-copy.db"
    unrelated.write_bytes(b"keep me")
    stale_sidecar = directory / "state-20261213T000000Z.db-wal"
    (directory / "state-20261213T000000Z.db").write_bytes(b"")
    stale_sidecar.write_bytes(b"")
    for name in ("20261210T090000Z", "20261211T080000Z", "20261211T090000Z"):
        (directory / f"state-{name}.db").write_bytes(b"")
    clock = StepClock()

    # When
    for _ in range(4):
        backup_state(database, keep=2, now=clock)

    # Then
    assert sorted(path.name for path in directory.iterdir()) == [
        "manual-copy.db",
        "state-20261211T090000Z.db",
        "state-20261213T040203Z.db",
    ]


def test_backup_removes_partial_copies_left_by_an_interrupted_backup(
    tmp_path: Path,
) -> None:
    # Given
    database = tmp_path / "state.db"
    _seed(database)
    directory = backup_directory(database)
    directory.mkdir()
    for name in (
        "state-20261212T131210Z.db.partial",
        "state-20261212T131210Z.db.partial-journal",
        "other.db.partial",
    ):
        (directory / name).write_bytes(b"unfinished")

    # When
    target = backup_state(database, keep=3, now=lambda: START)

    # Then
    assert target is not None
    assert {path.name for path in directory.iterdir()} == {
        target.name,
        "other.db.partial",
    }


@pytest.mark.parametrize("keep", [0])
def test_backup_is_disabled_when_keep_is_zero(tmp_path: Path, keep: int) -> None:
    # Given
    database = tmp_path / "state.db"
    _seed(database)

    # When / Then
    assert backup_state(database, keep=keep) is None
    assert not backup_directory(database).exists()


def test_backup_skips_a_database_that_does_not_exist_yet(tmp_path: Path) -> None:
    # When / Then
    assert backup_state(tmp_path / "state.db", keep=3) is None
    assert not backup_directory(tmp_path / "state.db").exists()


def test_backup_failure_is_logged_without_raising(
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
) -> None:
    # Given - the backup directory path is occupied by a file
    database = tmp_path / "state.db"
    _seed(database)
    backup_directory(database).write_bytes(b"not a directory")

    # When
    target = backup_state(database, keep=3)

    # Then
    assert target is None
    assert "State backup failed" in caplog.text


def test_reporter_does_not_start_when_disabled(tmp_path: Path) -> None:
    # Given
    reporter = StateBackupReporter(database_path=tmp_path / "state.db", keep=0)

    # When
    reporter.start()
    reporter.stop()

    # Then
    assert reporter._thread is None


def test_reporter_rejects_invalid_settings(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="keep"):
        StateBackupReporter(database_path=tmp_path / "state.db", keep=-1)
    with pytest.raises(ValueError, match="interval"):
        StateBackupReporter(database_path=tmp_path / "state.db", keep=1, interval=0)


def test_reporter_backs_up_on_its_interval(
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
) -> None:
    # Given
    caplog.set_level(logging.INFO)
    database = tmp_path / "state.db"
    _seed(database)
    reporter = StateBackupReporter(database_path=database, keep=2, interval=0.01)

    # When
    reporter.start()
    for _ in range(500):
        if "State backup written" in caplog.text:
            break
        reporter._stop.wait(0.01)
    reporter.stop()

    # Then
    assert "State backup written" in caplog.text
    assert list(backup_directory(database).glob("state-*.db"))


def test_state_backup_count_defaults_and_rejects_negative() -> None:
    assert AppConfig().state_backup_count == 7
    with pytest.raises(ValueError, match="state_backup_count"):
        AppConfig(state_backup_count=-1)
