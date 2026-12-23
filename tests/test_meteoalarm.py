"""MeteoAlarm warnings strategy tests."""

import copy
import json
from collections.abc import Mapping
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest
import requests

from rss2discord.fetch_errors import FeedFetchError
from rss2discord.providers.meteoalarm.bounds import MAX_METEOALARM_RESPONSE_BYTES
from rss2discord.providers.meteoalarm.strategy import MeteoAlarmStrategy
from rss2discord.transports import paced_scan
from tests.fakes import StubResponse

URL = "https://feeds.meteoalarm.org/api/v1/warnings/feeds-republic-of-north-macedonia"
FIXTURE = Path(__file__).parent / "fixtures" / "meteoalarm" / "warnings.json"


def fixture_payload() -> dict[str, Any]:
    payload: dict[str, Any] = json.loads(FIXTURE.read_text(encoding="utf-8"))
    return payload


def install(
    monkeypatch: pytest.MonkeyPatch,
    response: StubResponse | Exception,
) -> list[Mapping[str, str]]:
    seen_headers: list[Mapping[str, str]] = []

    def get(
        url: str,
        *,
        headers: Mapping[str, str],
        timeout: float,
        stream: bool,
        allow_redirects: bool,
    ) -> StubResponse:
        del url, timeout, stream, allow_redirects
        seen_headers.append(headers)
        if isinstance(response, Exception):
            raise response
        return response

    monkeypatch.setattr(paced_scan.requests, "get", get)
    return seen_headers


def respond(monkeypatch: pytest.MonkeyPatch, payload: object) -> None:
    install(monkeypatch, StubResponse(json.dumps(payload).encode()))


def test_meteoalarm_maps_a_real_warning_to_an_english_card(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Given
    respond(monkeypatch, fixture_payload())
    strategy = MeteoAlarmStrategy()

    # When
    entries, source_title = strategy.fetch_entries(URL)
    data = strategy.get_entry_data(entries[0])

    # Then
    assert source_title == "MeteoAlarm"
    assert [strategy.get_entry_id(entry) for entry in entries] == [
        "2.49.0.0.807.0.MK.111226142120.8190",
        "2.49.0.0.807.0.MK.111226142327.8191",
    ]
    assert data.title == "Yellow Snow Ice warning — Polog region"
    assert data.link == "https://uhmr.gov.mk/"
    # "Snow" only repeats the title, so the body is left empty.
    assert data.description == ""
    assert data.accent_color == 0xFFD60A
    assert data.timestamp == "2026-12-11T13:21:20+00:00"
    assert data.author == (
        "National Hydrometeorological Service - Republic of Macedonia"
    )
    assert data.categories == ()
    assert [(metric.label, metric.value) for metric in data.source_metrics] == [
        ("Severity", "Moderate"),
        ("From", "<t:1797008400:f>"),
        ("Until", "<t:1797069600:f>"),
    ]


def test_meteoalarm_orders_oldest_first_and_skips_non_actual_alerts(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Given
    payload = fixture_payload()
    newest, oldest = copy.deepcopy(payload["warnings"][1]), payload["warnings"][0]
    test_alert = copy.deepcopy(oldest)
    test_alert["alert"]["identifier"] = "test-alert"
    test_alert["alert"]["status"] = "Test"
    respond(monkeypatch, {"warnings": [newest, test_alert, oldest]})

    # When
    entries, _ = MeteoAlarmStrategy().fetch_entries(URL)

    # Then
    assert [entry.identifier for entry in entries] == [
        oldest["alert"]["identifier"],
        newest["alert"]["identifier"],
    ]


def test_meteoalarm_marks_updates_and_cancellations(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Given
    payload = fixture_payload()
    update, cancel = payload["warnings"]
    update["alert"]["msgType"] = "Update"
    cancel["alert"]["msgType"] = "Cancel"
    respond(monkeypatch, payload)
    strategy = MeteoAlarmStrategy()

    # When
    titles = [
        strategy.get_entry_data(entry).title for entry in strategy.fetch_entries(URL)[0]
    ]

    # Then
    assert titles == [
        "Updated: Yellow Snow Ice warning — Polog region",
        "Cancelled: Yellow Snow Ice warning — Northeastern region",
    ]


def test_meteoalarm_falls_back_to_the_first_language_and_meteoalarm_link(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Given - only the Macedonian info block, without a web link
    payload = fixture_payload()
    warning = payload["warnings"][0]
    macedonian = warning["alert"]["info"][1]
    macedonian.pop("web", None)
    warning["alert"]["info"] = [macedonian]
    respond(monkeypatch, {"warnings": [warning]})
    strategy = MeteoAlarmStrategy()

    # When
    entries, _ = strategy.fetch_entries(URL)
    data = strategy.get_entry_data(entries[0])

    # Then
    assert entries[0].description == macedonian["description"].strip()
    assert data.link == "https://meteoalarm.org/"


def test_meteoalarm_skips_malformed_warnings(monkeypatch: pytest.MonkeyPatch) -> None:
    # Given
    valid = fixture_payload()["warnings"][0]
    no_identifier = copy.deepcopy(valid)
    no_identifier["alert"]["identifier"] = ""
    no_sent = copy.deepcopy(valid)
    no_sent["alert"]["sent"] = "not a time"
    no_info = copy.deepcopy(valid)
    no_info["alert"]["info"] = []
    respond(
        monkeypatch,
        {"warnings": ["text", {"alert": "x"}, no_identifier, no_sent, no_info, valid]},
    )

    # When
    entries, _ = MeteoAlarmStrategy().fetch_entries(URL)

    # Then
    assert [entry.identifier for entry in entries] == [
        valid["alert"]["identifier"],
    ]


@pytest.mark.parametrize(
    ("status_code", "retryable"),
    [(500, True), (503, True), (429, True), (404, False)],
)
def test_meteoalarm_maps_http_errors(
    monkeypatch: pytest.MonkeyPatch,
    status_code: int,
    retryable: bool,
) -> None:
    # Given
    install(monkeypatch, StubResponse(b"", status_code))

    # When / Then
    with pytest.raises(FeedFetchError) as caught:
        MeteoAlarmStrategy().fetch_entries(URL)
    assert caught.value.status_code == status_code
    assert caught.value.retryable is retryable


def test_meteoalarm_maps_connection_errors_to_retryable(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Given
    install(monkeypatch, requests.ConnectionError("reset"))

    # When / Then
    with pytest.raises(FeedFetchError) as caught:
        MeteoAlarmStrategy().fetch_entries(URL)
    assert caught.value.retryable is True


@pytest.mark.parametrize("content", [b"not json", b"[]", b'{"warnings": {}}'])
def test_meteoalarm_rejects_invalid_responses(
    monkeypatch: pytest.MonkeyPatch,
    content: bytes,
) -> None:
    # Given
    install(monkeypatch, StubResponse(content))

    # When / Then
    with pytest.raises(FeedFetchError) as caught:
        MeteoAlarmStrategy().fetch_entries(URL)
    assert caught.value.cause_type == "InvalidResponse"


def test_meteoalarm_rejects_an_oversized_response(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Given
    install(monkeypatch, StubResponse(b" " * (MAX_METEOALARM_RESPONSE_BYTES + 1)))

    # When / Then
    with pytest.raises(FeedFetchError):
        MeteoAlarmStrategy().fetch_entries(URL)


def test_meteoalarm_requests_json_with_a_user_agent(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Given
    headers = install(
        monkeypatch,
        StubResponse(json.dumps({"warnings": []}).encode()),
    )

    # When
    entries, _ = MeteoAlarmStrategy().fetch_entries(URL)

    # Then
    assert entries == []
    assert headers[0]["Accept"] == "application/json"
    assert headers[0]["User-Agent"].startswith("rss2discord/")


def test_meteoalarm_keeps_a_body_that_only_shares_letters_with_the_title(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Given - "low" appears inside "Yellow" but is not a word of the title
    respond(monkeypatch, fixture_payload())
    strategy = MeteoAlarmStrategy()
    entries, _title = strategy.fetch_entries(URL)
    warning = replace(entries[0], description="low", instruction="")

    # When / Then
    assert strategy.get_entry_data(warning).description == "low"
