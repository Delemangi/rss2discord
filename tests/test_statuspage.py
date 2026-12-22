import json
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from rss2discord.app import RSSToDiscord
from rss2discord.configuration import AppConfig, FeedConfig
from rss2discord.delivery_store import DeliveryStore
from rss2discord.fetch_errors import FeedFetchError
from rss2discord.models import EntryData, SourceMetric
from rss2discord.providers.statuspage.bounds import IMPACT_COLORS, RESOLVED_COLOR
from rss2discord.providers.statuspage.catalog import StatusPage
from rss2discord.providers.statuspage.strategy import StatuspageStrategy
from rss2discord.transports import paced_scan
from tests.app_helpers import FakeSender

type JsonObject = dict[str, object]
PAGE_URL = "https://www.githubstatus.com/"
STARTED = datetime.now(UTC).replace(microsecond=0) - timedelta(hours=3)


def incident(incident_id: str = "abc123", **overrides: object) -> JsonObject:
    return {
        "id": incident_id,
        "name": "Incident with Actions",
        "status": "investigating",
        "impact": "major",
        "created_at": STARTED.isoformat(),
        "updated_at": STARTED.isoformat(),
        "resolved_at": None,
        "incident_updates": [
            {"body": "We are <b>investigating</b> &amp; will update."},
            {"body": "First report."},
        ],
        "components": [{"name": "Actions"}, {"name": "Pages"}],
        **overrides,
    }


def resolved(incident_id: str = "abc123", **overrides: object) -> JsonObject:
    ended = (STARTED + timedelta(hours=1, minutes=5)).isoformat()
    return incident(
        incident_id,
        **{"status": "resolved", "resolved_at": ended, "updated_at": ended} | overrides,
    )


def history(*incidents: object) -> bytes:
    return json.dumps({"page": {"name": "GitHub"}, "incidents": incidents}).encode()


def serve(monkeypatch: pytest.MonkeyPatch, *pages: bytes) -> list[str]:
    requested: list[str] = []
    remaining = iter(pages)

    def fetch(_scan: object, url: str) -> bytes:
        requested.append(url)
        return next(remaining)

    monkeypatch.setattr(paced_scan.PacedScan, "fetch", fetch)
    return requested


def card(monkeypatch: pytest.MonkeyPatch, item: JsonObject) -> EntryData:
    serve(monkeypatch, history(item))
    strategy = StatuspageStrategy()
    (entry,) = strategy.fetch_entries(f"{PAGE_URL}?impact=none")[0]
    return strategy.get_entry_data(entry)


def test_an_open_incident_card(monkeypatch: pytest.MonkeyPatch) -> None:
    data = card(monkeypatch, incident())

    assert data.title == "Incident with Actions"
    assert data.link == "https://www.githubstatus.com/incidents/abc123"
    assert data.description == "We are investigating & will update."
    assert data.timestamp == STARTED.isoformat()
    assert data.accent_color == IMPACT_COLORS["major"]
    assert data.source_metrics == (
        SourceMetric("Impact", "Major"),
        SourceMetric("Affected", "Actions, Pages"),
    )


def test_a_resolved_incident_card_says_how_long_it_lasted(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    data = card(
        monkeypatch,
        resolved(components=[{"name": f"C{number}"} for number in range(7)]),
    )

    assert data.title == "Resolved: Incident with Actions"
    assert data.accent_color == RESOLVED_COLOR
    assert data.source_metrics[1:] == (
        SourceMetric("Affected", "C0, C1, C2, C3, C4 and 2 more"),
        SourceMetric("Lasted", "1 h 5 min"),
    )


def test_an_incident_published_after_the_fact_has_no_duration(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    data = card(
        monkeypatch,
        resolved(resolved_at=None, status="postmortem", updated_at=STARTED.isoformat()),
    )

    assert data.title.startswith("Resolved: ")
    assert [metric.label for metric in data.source_metrics] == ["Impact", "Affected"]


def test_the_first_outage_after_a_quiet_start_posts_its_start_and_end(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    minor = incident("minor1", impact="minor")
    requested = serve(
        monkeypatch,
        history(minor),
        history(incident(), minor),
        history(incident(), minor),
        history(resolved(), minor),
        history(resolved(), minor),
    )
    feed = FeedConfig(
        id="github-status",
        strategy="statuspage",
        url=PAGE_URL,
        webhook="https://discord.example.test/hook",
    )
    sender = FakeSender([True, True])

    with DeliveryStore(tmp_path / "state.db") as store:
        app = RSSToDiscord(
            AppConfig(feeds=(feed,), delay_between_posts=0),
            store,
            sender,
        )
        for _ in range(5):
            app.process_feed(feed)

    assert set(requested) == {"https://www.githubstatus.com/api/v2/incidents.json"}
    assert [message.entry.title for message in sender.messages] == [
        "Incident with Actions",
        "Resolved: Incident with Actions",
    ]


@pytest.mark.parametrize(
    ("query", "expected"),
    [
        ("", ["major1", "critical1"]),
        ("?impact=critical", ["critical1"]),
        ("?impact=minor", ["minor1", "major1", "critical1"]),
    ],
)
def test_incidents_below_the_minimum_impact_are_left_out(
    monkeypatch: pytest.MonkeyPatch,
    query: str,
    expected: list[str],
) -> None:
    impacts = ("none", "minor", "major", "critical", "unheard-of")
    serve(
        monkeypatch,
        history(
            *(
                incident(f"{impact.replace('-', '')}1", impact=impact)
                for impact in impacts
            ),
        ),
    )
    strategy = StatuspageStrategy()

    entries, _ = strategy.fetch_entries(f"{PAGE_URL}{query}")

    assert [strategy.get_entry_id(entry) for entry in entries] == expected


@pytest.mark.parametrize("content", [b"<html>", b"{}", history({"id": "abc"})])
def test_an_unreadable_history_fails(
    monkeypatch: pytest.MonkeyPatch,
    content: bytes,
) -> None:
    serve(monkeypatch, content)

    with pytest.raises(FeedFetchError, match="InvalidResponse"):
        StatuspageStrategy().fetch_entries(PAGE_URL)


@pytest.mark.parametrize(
    "url",
    [
        "http://www.githubstatus.com/",
        "https://www.githubstatus.com/history",
        "https://www.githubstatus.com:8443/",
        "https://user@www.githubstatus.com/",
        "https://www.githubstatus.com/#top",
        "https://www.githubstatus.com/?impact=huge",
        "https://www.githubstatus.com/?severity=major",
        "https://www.githubstatus.com/?impact",
        "https://www.githubstatus.com:port/",
    ],
)
def test_only_a_status_pages_home_url_is_accepted(url: str) -> None:
    with pytest.raises(FeedFetchError, match="InvalidUrl"):
        StatusPage.from_url(url)
