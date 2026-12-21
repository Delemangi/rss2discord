import json

import pytest

from rss2discord.fetch_errors import FeedFetchError
from rss2discord.providers.cisa_kev.bounds import (
    CISA_KEV_COLOR,
    CISA_KEV_RANSOMWARE_COLOR,
    CISA_KEV_RECENT_ENTRIES,
    CISA_KEV_URL,
)
from rss2discord.providers.cisa_kev.catalog import CisaKevClient, parse_catalog
from rss2discord.providers.cisa_kev.strategy import CisaKevStrategy
from rss2discord.transports import paced_scan

JsonObject = dict[str, object]


def entry(cve_id: str, added: str = "2026-12-18", **overrides: object) -> JsonObject:
    values: JsonObject = {
        "cveID": cve_id,
        "vendorProject": "Mitel",
        "product": "MiCollab",
        "vulnerabilityName": "Mitel MiCollab OS Command Injection Vulnerability",
        "dateAdded": added,
        "shortDescription": "Mitel MiCollab contains an OS command injection.",
        "requiredAction": "Apply mitigations per vendor instructions.",
        "dueDate": "2026-12-21",
        "knownRansomwareCampaignUse": "Unknown",
        "notes": "https://example.test/advisory",
        "cwes": ["CWE-78"],
    }
    values.update(overrides)
    return values


def catalog(*entries: JsonObject, released: str = "2026-12-18T19:46:51.5617Z") -> bytes:
    return json.dumps(
        {
            "title": "CISA Catalog of Known Exploited Vulnerabilities",
            "catalogVersion": "2026.12.18",
            "dateReleased": released,
            "count": len(entries),
            "vulnerabilities": list(entries),
        },
    ).encode()


def serve(monkeypatch: pytest.MonkeyPatch, content: bytes) -> list[str]:
    requested: list[str] = []

    def fetch(_scan: object, url: str) -> bytes:
        requested.append(url)
        return content

    monkeypatch.setattr(paced_scan.PacedScan, "fetch", fetch)
    return requested


def test_cisa_kev_announces_recent_additions_oldest_first(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    requested = serve(
        monkeypatch,
        catalog(
            entry("CVE-2026-0003"),
            entry("CVE-2022-32793", added="2026-12-16"),
            entry("CVE-2026-0001"),
        ),
    )
    strategy = CisaKevStrategy()

    entries, label = strategy.fetch_entries(CISA_KEV_URL)

    assert label == "CISA KEV"
    assert requested == [CISA_KEV_URL]
    assert [strategy.get_entry_id(item) for item in entries] == [
        "CVE-2022-32793",
        "CVE-2026-0001",
        "CVE-2026-0003",
    ]


def test_cisa_kev_keeps_only_the_most_recent_window(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    serve(
        monkeypatch,
        catalog(
            *(
                entry(f"CVE-2020-{number:05d}", added="2020-01-01")
                for number in range(CISA_KEV_RECENT_ENTRIES)
            ),
            entry("CVE-2026-0001"),
        ),
    )

    entries, _ = CisaKevStrategy().fetch_entries(CISA_KEV_URL)

    assert len(entries) == CISA_KEV_RECENT_ENTRIES
    assert entries[-1].cve_id == "CVE-2026-0001"
    assert entries[0].cve_id == "CVE-2020-00001"


def test_cisa_kev_card_dates_same_day_additions_by_the_release(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    serve(
        monkeypatch,
        catalog(entry("CVE-2026-0001"), entry("CVE-2025-4123", added="2026-12-16")),
    )
    strategy = CisaKevStrategy()
    older, newest = strategy.fetch_entries(CISA_KEV_URL)[0]

    data = strategy.get_entry_data(newest)

    assert (
        data.title == "CVE-2026-0001: Mitel MiCollab OS Command Injection Vulnerability"
    )
    assert data.link == "https://nvd.nist.gov/vuln/detail/CVE-2026-0001"
    assert data.description == "Mitel MiCollab contains an OS command injection."
    assert data.timestamp == "2026-12-18T19:46:51.561700+00:00"
    assert data.accent_color == CISA_KEV_COLOR
    assert [(metric.label, metric.value) for metric in data.source_metrics] == [
        ("Vendor", "Mitel"),
        ("Product", "MiCollab"),
        ("Added", "2026-12-18"),
        ("Due", "2026-12-21"),
    ]
    assert strategy.get_entry_data(older).timestamp == "2026-12-16T00:00:00+00:00"


def test_cisa_kev_highlights_known_ransomware_use(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    serve(
        monkeypatch,
        catalog(
            entry("CVE-2026-0001", knownRansomwareCampaignUse="Known", dueDate=None),
        ),
    )
    strategy = CisaKevStrategy()
    (item,) = strategy.fetch_entries(CISA_KEV_URL)[0]

    data = strategy.get_entry_data(item)

    assert data.accent_color == CISA_KEV_RANSOMWARE_COLOR
    assert [(metric.label, metric.value) for metric in data.source_metrics][-1] == (
        "Ransomware",
        "Known use",
    )
    assert "Due" not in [metric.label for metric in data.source_metrics]


def test_cisa_kev_skips_malformed_entries(caplog: pytest.LogCaptureFixture) -> None:
    parsed = parse_catalog(
        catalog(
            entry("CVE-2026-0001"),
            entry("not-a-cve"),
            entry("CVE-2026-0002", dateAdded="yesterday"),
            {"cveID": "CVE-2026-0003"},
        ),
    )

    assert [item.cve_id for item in parsed.entries] == ["CVE-2026-0001"]
    assert "Skipped 3 malformed CISA KEV entries" in caplog.text


@pytest.mark.parametrize(
    ("content", "cause"),
    [
        (b"not json", "InvalidResponse"),
        (b"[]", "InvalidResponse"),
        (json.dumps({"dateReleased": "2026-12-18"}).encode(), "InvalidResponse"),
        (
            json.dumps({"dateReleased": "2026-12-18", "vulnerabilities": {}}).encode(),
            "InvalidResponse",
        ),
        (catalog(), "EmptyCatalog"),
        (catalog(entry("CVE-2026-0001"), released="soon"), "InvalidResponse"),
    ],
)
def test_cisa_kev_rejects_an_unusable_catalog(content: bytes, cause: str) -> None:
    with pytest.raises(FeedFetchError, match=cause):
        parse_catalog(content)


def test_cisa_kev_only_fetches_the_official_catalog_url() -> None:
    kev_client = CisaKevClient(sleep=lambda _: None)

    with pytest.raises(FeedFetchError, match="InvalidUrl"):
        kev_client.fetch_catalog(
            "https://evil.example/known_exploited_vulnerabilities.json",
        )
