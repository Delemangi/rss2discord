import json
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from rss2discord.app import RSSToDiscord
from rss2discord.configuration import AppConfig, FeedConfig
from rss2discord.delivery_store import DeliveryStore
from rss2discord.fetch_errors import FeedFetchError
from rss2discord.models import SourceMetric
from rss2discord.providers.github_advisories.catalog import AdvisorySource
from rss2discord.providers.github_advisories.strategy import GitHubAdvisoriesStrategy
from rss2discord.transports import paced_scan
from tests.app_helpers import FakeSender

URL = "https://api.github.com/repos/blakeblackshear/frigate/security-advisories"

type JsonObject = dict[str, object]


def advisory(suffix: str, **overrides: object) -> JsonObject:
    return {
        "ghsa_id": f"GHSA-aaaa-bbbb-{suffix}",
        "cve_id": None,
        "summary": f"Advisory {suffix}",
        "description": "Details",
        "severity": "high",
        "published_at": (datetime.now(UTC) - timedelta(hours=1)).isoformat(),
        "withdrawn_at": None,
        "vulnerabilities": [
            {
                "package": {"ecosystem": "pip", "name": "frigate"},
                "vulnerable_version_range": "<= 0.18.3",
                "patched_versions": ">= 0.18.4",
            },
        ],
        "cvss_severities": {
            "cvss_v3": {"vector_string": None, "score": None},
            "cvss_v4": {"vector_string": None, "score": None},
        },
        **overrides,
    }


def listing(*advisories: object) -> bytes:
    return json.dumps(advisories).encode()


def serve(monkeypatch: pytest.MonkeyPatch, *pages: bytes) -> list[str]:
    requested: list[str] = []
    remaining = iter(pages)

    def fetch(_scan: object, url: str) -> bytes:
        requested.append(url)
        return next(remaining)

    monkeypatch.setattr(paced_scan.PacedScan, "fetch", fetch)
    return requested


def test_an_advisory_shows_its_severity_and_fixed_version(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    requested = serve(
        monkeypatch,
        listing(
            advisory(
                "0002",
                summary="Authentication Bypass",
                severity="critical",
                cve_id="CVE-2026-1234",
                cvss_severities={"cvss_v3": {"score": 9.1}, "cvss_v4": None},
            ),
            advisory("0001"),
        ),
    )
    strategy = GitHubAdvisoriesStrategy()

    entries, title = strategy.fetch_entries(URL)

    assert requested == [
        f"{URL}?state=published&sort=published&direction=desc&per_page=100",
    ]
    assert title == "GitHub Advisories"
    assert [strategy.get_entry_id(entry) for entry in entries] == [
        "GHSA-aaaa-bbbb-0001",
        "GHSA-aaaa-bbbb-0002",
    ]
    data = strategy.get_entry_data(entries[1])
    assert data.title == "Authentication Bypass"
    assert data.link == (
        "https://github.com/blakeblackshear/frigate"
        "/security/advisories/GHSA-aaaa-bbbb-0002"
    )
    assert data.source_metrics == (
        SourceMetric("Severity", "Critical (9.1)"),
        SourceMetric("Fixed in", "0.18.4"),
        SourceMetric("Affected", "<= 0.18.3"),
        SourceMetric("CVE", "CVE-2026-1234"),
    )
    assert data.accent_color == 0xE02424


@pytest.mark.parametrize(
    ("packages", "fixed", "affected"),
    [
        (None, "Not listed", None),
        (
            [{"vulnerable_version_range": "<= 2", "patched_versions": ""}],
            "Not listed",
            "<= 2",
        ),
        (
            [
                {"vulnerable_version_range": "< 3", "patched_versions": "≥ 3, ≥ 4.1"},
                {"vulnerable_version_range": "< 3", "patched_versions": "5"},
            ],
            "3, 4.1, 5",
            "< 3",
        ),
        (
            [{"patched_versions": str(version)} for version in range(1, 8)],
            "1, 2, 3, 4, 5 and 2 more",
            None,
        ),
    ],
)
def test_versions_are_listed_once(
    monkeypatch: pytest.MonkeyPatch,
    packages: object,
    fixed: str,
    affected: str | None,
) -> None:
    serve(monkeypatch, listing(advisory("0001", vulnerabilities=packages)))
    strategy = GitHubAdvisoriesStrategy()

    entries, _ = strategy.fetch_entries(URL)

    metrics = {
        metric.label: metric.value
        for metric in strategy.get_entry_data(entries[0]).source_metrics
    }
    assert metrics["Fixed in"] == fixed
    assert metrics.get("Affected") == affected


@pytest.mark.parametrize(
    ("query", "expected"),
    [
        ("", ["none", "crit", "high"]),
        ("?min_severity=critical", ["none", "crit"]),
        ("?min_severity=low", ["none", "crit", "high", "medi", "lowx"]),
    ],
)
def test_advisories_below_the_minimum_severity_are_left_out(
    monkeypatch: pytest.MonkeyPatch,
    query: str,
    expected: list[str],
) -> None:
    serve(
        monkeypatch,
        listing(
            advisory("lowx", severity="low"),
            advisory("medi", severity="medium"),
            advisory("high"),
            advisory("crit", severity="critical"),
            advisory("none", severity=None),
            advisory("gone", withdrawn_at="2026-12-20T00:00:00Z"),
        ),
    )
    strategy = GitHubAdvisoriesStrategy()

    entries, _ = strategy.fetch_entries(f"{URL}{query}")

    assert [entry.advisory.id[-4:] for entry in entries] == expected


def test_the_first_advisory_of_a_repository_without_any_is_posted_once(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    serve(
        monkeypatch,
        listing(),
        listing(advisory("0001")),
        listing(advisory("0001")),
    )
    feed = FeedConfig(
        id="frigate-advisories",
        strategy="github_advisories",
        url=URL,
        webhook="https://discord.example.test/hook",
    )
    sender = FakeSender([True])

    with DeliveryStore(tmp_path / "state.db") as store:
        app = RSSToDiscord(
            AppConfig(feeds=(feed,), delay_between_posts=0),
            store,
            sender,
        )
        for _ in range(3):
            app.process_feed(feed)

    assert [message.entry.title for message in sender.messages] == ["Advisory 0001"]


@pytest.mark.parametrize("content", [b"<html>", b"{}", listing({"ghsa_id": "x"})])
def test_an_unreadable_response_fails(
    monkeypatch: pytest.MonkeyPatch,
    content: bytes,
) -> None:
    serve(monkeypatch, content)

    with pytest.raises(FeedFetchError, match="InvalidResponse"):
        GitHubAdvisoriesStrategy().fetch_entries(URL)


@pytest.mark.parametrize(
    "url",
    [
        "http://api.github.com/repos/a/b/security-advisories",
        "https://github.com/a/b/security/advisories",
        "https://api.github.com/repos/a/security-advisories",
        "https://user@api.github.com/repos/a/b/security-advisories",
        f"{URL}/GHSA-aaaa-bbbb-0001",
        f"{URL}#top",
        f"{URL}?min_severity=huge",
        f"{URL}?min_severity",
        f"{URL}?severity=high",
        f"{URL}?min_severity=low&min_severity=high",
    ],
)
def test_only_a_repositorys_advisories_url_is_accepted(url: str) -> None:
    with pytest.raises(FeedFetchError, match="InvalidUrl"):
        AdvisorySource.from_url(url)
