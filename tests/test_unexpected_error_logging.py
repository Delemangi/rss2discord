"""Unexpected feed errors name their code location as often as health logs."""

import logging
from pathlib import Path

import pytest

from rss2discord.delivery_store import DeliveryStore
from rss2discord.fetch_errors import FeedFetchError
from rss2discord.runtime.health import record_fetch_failure

UNEXPECTED = "Unexpected ValueError in ordinary job for feed tablets at "


def _raise_parser_bug() -> None:
    msg = "https://example.test/?token=secret"
    raise ValueError(msg)


def _parser_bug() -> ValueError:
    try:
        _raise_parser_bug()
    except ValueError as error:
        return error
    raise AssertionError("unreachable")


def test_location_is_logged_with_the_health_transition_only(
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.ERROR)
    with DeliveryStore(tmp_path / "state.db") as store:
        for attempted_at in (1_000, 1_060, 1_120):
            record_fetch_failure(
                store,
                "tablets",
                "ordinary",
                _parser_bug(),
                attempted_at,
                duration_ms=5,
            )

    located = [message for message in caplog.messages if message.startswith(UNEXPECTED)]
    assert len(located) == 1
    assert "_raise_parser_bug <- " in located[0]
    assert "test_unexpected_error_logging.py:" in located[0]
    assert "secret" not in caplog.text


def test_fetch_errors_log_no_location(
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.ERROR)
    with DeliveryStore(tmp_path / "state.db") as store:
        record_fetch_failure(
            store,
            "tablets",
            "ordinary",
            FeedFetchError("pazar3", "ReadTimeout"),
            1_000,
            duration_ms=5,
        )

    assert "Unexpected" not in caplog.text
    assert "health=failed cause=ReadTimeout" in caplog.text
