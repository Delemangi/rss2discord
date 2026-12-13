"""Rotating log files next to the state database."""

import logging
from collections.abc import Iterator
from pathlib import Path

import pytest

from rss2discord.configuration import AppConfig
from rss2discord.log_files import LOG_FILE_NAME, log_directory, log_files

LOGGER = logging.getLogger("rss2discord.tests.log_files")


@pytest.fixture(autouse=True)
def _info_level() -> Iterator[None]:
    root = logging.getLogger()
    previous = root.level
    root.setLevel(logging.INFO)
    yield
    root.setLevel(previous)


def _handlers() -> list[logging.Handler]:
    return list(logging.getLogger().handlers)


def test_log_files_write_records_next_to_the_database(tmp_path: Path) -> None:
    # Given
    database = tmp_path / "data" / "state.db"
    before = _handlers()

    # When
    with log_files(database, count=5) as path:
        LOGGER.info("scan finished for %s", "feed-a")

    # Then
    assert path == tmp_path / "data" / "logs" / LOG_FILE_NAME
    text = path.read_text(encoding="utf-8")
    assert " - rss2discord.tests.log_files - INFO - scan finished for feed-a" in text
    assert _handlers() == before


def test_log_files_stop_writing_after_the_block(tmp_path: Path) -> None:
    # Given
    database = tmp_path / "state.db"
    with log_files(database, count=2) as path:
        LOGGER.info("inside")

    # When
    LOGGER.info("outside")

    # Then
    assert path is not None
    text = path.read_text(encoding="utf-8")
    assert "inside" in text
    assert "outside" not in text


def test_log_files_rotate_and_keep_the_configured_count(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Given - a tiny size cap so each record rotates
    monkeypatch.setattr("rss2discord.log_files.LOG_FILE_MAX_BYTES", 200)
    database = tmp_path / "state.db"

    # When
    with log_files(database, count=3):
        for index in range(10):
            LOGGER.info("record %d %s", index, "x" * 150)

    # Then
    names = sorted(path.name for path in log_directory(database).iterdir())
    assert names == [LOG_FILE_NAME, f"{LOG_FILE_NAME}.1", f"{LOG_FILE_NAME}.2"]


def test_log_files_keep_two_files_when_one_is_configured(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Given
    monkeypatch.setattr("rss2discord.log_files.LOG_FILE_MAX_BYTES", 200)
    database = tmp_path / "state.db"

    # When
    with log_files(database, count=1):
        for index in range(10):
            LOGGER.info("record %d %s", index, "x" * 150)

    # Then - the size cap still holds instead of one file growing unbounded
    paths = sorted(log_directory(database).iterdir())
    assert [path.name for path in paths] == [LOG_FILE_NAME, f"{LOG_FILE_NAME}.1"]
    assert all(path.stat().st_size < 400 for path in paths)


def test_log_files_disabled_with_zero(tmp_path: Path) -> None:
    database = tmp_path / "state.db"

    with log_files(database, count=0) as path:
        LOGGER.info("not written")

    assert path is None
    assert not log_directory(database).exists()


def test_log_files_unavailable_directory_falls_back_to_stdout(
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
) -> None:
    # Given - a file where the log directory should be
    database = tmp_path / "state.db"
    log_directory(database).write_text("", encoding="utf-8")
    before = _handlers()

    # When
    with log_files(database, count=5) as path:
        LOGGER.info("still logged")

    # Then
    assert path is None
    assert "Log file unavailable" in caplog.text
    assert "still logged" in caplog.text
    assert _handlers() == before


def test_log_file_count_defaults_and_rejects_negative() -> None:
    assert AppConfig().log_file_count == 5
    with pytest.raises(ValueError, match="log_file_count"):
        AppConfig(log_file_count=-1)
