import json
import os
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from rss2discord.app import RSSToDiscord
from rss2discord.configuration import AppConfig, FeedConfig
from rss2discord.delivery_store import DeliveryStore
from rss2discord.fetch_errors import FeedFetchError
from rss2discord.models import SourceMetric
from rss2discord.providers.github_advisories.catalog import AdvisorySource
from rss2discord.providers.github_advisories.models import AffectedPackage
from rss2discord.providers.github_advisories.strategy import GitHubAdvisoriesStrategy
from rss2discord.providers.github_advisories.versions import describe_installed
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


@pytest.mark.parametrize(
    ("installed", "ranges", "verdict"),
    [
        ("0.18.2", [(">= 0.18.0, <= 0.18.2", ">= 0.18.3")], " (affected)"),
        ("0.18.4", [(">= 0.17.0", ">= 0.18.4")], " (already fixed)"),
        ("2.11.3", [("< v2.11.4", "v2.11.4")], " (affected)"),
        ("2026.6.2", [(">= 2026.5.1 < 2026.7.1", "2026.7.1")], " (affected)"),
        ("0.18", [("<= 0.18.0", "0.18.1")], " (affected)"),
        ("0.18.0", [("<= 0.17.2", ">=0.18.0-rc1")], " (already fixed)"),
        ("0.17.1", [("0.17.1", None)], " (affected)"),
        # Several release lines, each with its own fix.
        (
            "2026.10.33",
            [
                (">= 2026.9.2, < 2026.10.33", "2026.10.33"),
                (">= 2026.11.1, < 2026.11.4", "2026.11.4"),
            ],
            " (already fixed)",
        ),
        (
            "2026.11.2",
            [
                (">= 2026.9.2, < 2026.10.33", "2026.10.33"),
                (">= 2026.11.1, < 2026.11.4", "2026.11.4"),
            ],
            " (affected)",
        ),
        # The Docker Engine and its Go module are numbered separately.
        ("29.10.2", [("<=v2.0.0-beta.28", "v2.0.0-beta.29")], ""),
        (
            "29.9.1",
            [("<=v2.0.0-beta.28", "v2.0.0-beta.29"), ("< 29.9.3", "29.9.3")],
            " (affected)",
        ),
        ("29.10.2", [("<= v28.5.2", "None")], ""),
        ("29.10.2", [(">= 1.12", ">= 23.0.3, >= 20.10.24")], ""),
        # Nothing says that a later version has the fix.
        ("2.11.9", [("<=2.11.2", "")], ""),
        ("0.16.4", [("0.17.1", ">=0.17.2")], ""),
        ("25.0.1", [("<= v25.0.5, <= v26.0.2", "> v26.1.4")], ""),
        ("1.0", [("N/A", "")], ""),
        ("1.0", [(None, None)], ""),
        ("1.0", [], ""),
        ("latest", [("< 2", "2")], ""),
    ],
)
def test_the_running_version_is_judged_only_when_the_advisory_is_clear(
    installed: str,
    ranges: list[tuple[str | None, str | None]],
    verdict: str,
) -> None:
    packages = [
        AffectedPackage(vulnerable_version_range=affected, patched_versions=patched)
        for affected, patched in ranges
    ]

    assert describe_installed(installed, packages) == f"{installed}{verdict}"


@pytest.mark.parametrize(
    ("content", "age_hours", "expected"),
    [
        ('{"blakeblackshear/frigate": "0.18.2"}', 1, "0.18.2 (affected)"),
        ('{"blakeblackshear/frigate": "0.18.2"}', 25, None),
        ('{"caddyserver/caddy": "2.11.9"}', 1, None),
        ("not json", 1, None),
        (None, 1, None),
    ],
)
def test_the_running_version_comes_from_a_recent_versions_file(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    content: str | None,
    age_hours: int,
    expected: str | None,
) -> None:
    path = tmp_path / "versions.json"
    if content is not None:
        path.write_text(content, encoding="utf-8")
        changed = (datetime.now(UTC) - timedelta(hours=age_hours)).timestamp()
        os.utime(path, (changed, changed))
    monkeypatch.setenv("INSTALLED_VERSIONS_PATH", str(path))
    serve(monkeypatch, listing(advisory("0001")))
    strategy = GitHubAdvisoriesStrategy()

    entries, _ = strategy.fetch_entries(URL)

    metrics = {
        metric.label: metric.value
        for metric in strategy.get_entry_data(entries[0]).source_metrics
    }
    assert metrics.get("Running") == expected
    assert metrics["Fixed in"] == "0.18.4"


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
