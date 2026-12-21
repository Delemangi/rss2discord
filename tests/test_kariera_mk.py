import json

import pytest

from rss2discord.fetch_errors import FeedFetchError
from rss2discord.providers.kariera_mk.bounds import (
    KARIERA_MK_COLOR,
    KARIERA_MK_STATE_COLOR,
    MAX_KARIERA_MK_PAGES,
)
from rss2discord.providers.kariera_mk.catalog import KarieraMkClient, query_url
from rss2discord.providers.kariera_mk.strategy import KarieraMkStrategy
from rss2discord.transports import paced_scan

JsonObject = dict[str, object]
JOBS_URL = "https://kariera.mk/api/v1/jobs"


def job(job_id: str, posted: str = "2026-12-18", **overrides: object) -> JsonObject:
    values: JsonObject = {
        "id": job_id,
        "title": "DWH Developer",
        "url": f"https://kariera.mk/job/{job_id}/dwh-developer",
        "status": "active",
        "kind": "employment",
        "datePosted": posted,
        "validThrough": "2027-01-04",
        "category": {"id": 1, "name": "Вработување"},
        "occupation": {"id": 4, "name": "Програмер/Информатичар"},
        "location": {"id": 59, "name": "Скопје", "nameEn": None},
        "company": {"id": "c1", "name": "A1 Македонија", "url": None},
        "salary": {"min": 60000, "max": 90000, "currency": "MKD"},
        "description": None,
    }
    values.update(overrides)
    return values


def page(*jobs: JsonObject, has_more: bool = False) -> bytes:
    return json.dumps({"page": 1, "hasMore": has_more, "items": list(jobs)}).encode()


def serve(monkeypatch: pytest.MonkeyPatch, *pages: bytes) -> list[str]:
    requested: list[str] = []
    remaining = list(pages)

    def fetch(_scan: object, url: str) -> bytes:
        requested.append(url)
        return remaining.pop(0)

    monkeypatch.setattr(paced_scan.PacedScan, "fetch", fetch)
    monkeypatch.setattr(paced_scan.PacedScan, "pause", lambda _scan, _seconds: None)
    return requested


def test_kariera_pages_through_active_jobs_oldest_first(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    requested = serve(
        monkeypatch,
        page(job("b", "2026-12-19"), job("a", "2026-12-20"), has_more=True),
        page(job("c", "2026-12-17"), job("a", "2026-12-20")),
    )
    strategy = KarieraMkStrategy()

    entries, label = strategy.fetch_entries(f"{JOBS_URL}?occupationId=4&page=9")

    assert label == "Kariera.mk"
    assert requested == [
        f"{JOBS_URL}?occupationId=4&status=active&page=1&limit=50",
        f"{JOBS_URL}?occupationId=4&status=active&page=2&limit=50",
    ]
    assert [strategy.get_entry_id(item) for item in entries] == ["c", "b", "a"]


def test_kariera_stops_at_the_page_limit(monkeypatch: pytest.MonkeyPatch) -> None:
    requested = serve(
        monkeypatch,
        *(page(job(f"j{n}"), has_more=True) for n in range(MAX_KARIERA_MK_PAGES)),
    )

    jobs = KarieraMkClient(sleep=lambda _: None).fetch_jobs(JOBS_URL)

    assert len(requested) == MAX_KARIERA_MK_PAGES
    assert len(jobs) == MAX_KARIERA_MK_PAGES


def test_kariera_card_shows_company_role_salary_and_deadline(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    serve(monkeypatch, page(job("a")))
    strategy = KarieraMkStrategy()
    (item,) = strategy.fetch_entries(JOBS_URL)[0]

    data = strategy.get_entry_data(item)

    assert data.title == "DWH Developer"
    assert data.link == "https://kariera.mk/job/a/dwh-developer"
    assert data.timestamp == "2026-12-18T00:00:00+00:00"
    assert data.accent_color == KARIERA_MK_COLOR
    assert [(metric.label, metric.value) for metric in data.source_metrics] == [
        ("Company", "A1 Македонија"),
        ("Location", "Скопје"),
        ("Role", "Програмер/Информатичар"),
        ("Salary", "60,000-90,000 MKD"),
        ("Apply by", "2027-01-04"),
    ]


def test_kariera_public_sector_card(monkeypatch: pytest.MonkeyPatch) -> None:
    serve(
        monkeypatch,
        page(
            job(
                "s",
                kind="public-sector",
                url="https://kariera.mk/state-job/s/sekretar",
                company="Државен музички училишен центар",
                location={"id": 1, "name": None, "nameEn": "Shtip"},
                occupation=None,
                salary=None,
                validThrough=None,
            ),
        ),
    )
    strategy = KarieraMkStrategy()
    (item,) = strategy.fetch_entries("https://kariera.mk/api/v1/state-jobs")[0]

    data = strategy.get_entry_data(item)

    assert data.accent_color == KARIERA_MK_STATE_COLOR
    assert [(metric.label, metric.value) for metric in data.source_metrics] == [
        ("Company", "Државен музички училишен центар"),
        ("Location", "Shtip"),
    ]


def test_kariera_skips_malformed_jobs(
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    serve(
        monkeypatch,
        page(
            job("ok"),
            job("bad", url="https://evil.example/job"),
            job("late", datePosted="soon"),
        ),
    )

    jobs = KarieraMkClient(sleep=lambda _: None).fetch_jobs(JOBS_URL)

    assert [item.id for item in jobs] == ["ok"]
    assert "Skipped 2 malformed Kariera.mk jobs" in caplog.text


@pytest.mark.parametrize("content", [b"not json", b"[]", b'{"items": []}'])
def test_kariera_rejects_an_unusable_page(
    monkeypatch: pytest.MonkeyPatch,
    content: bytes,
) -> None:
    serve(monkeypatch, content)
    client = KarieraMkClient(sleep=lambda _: None)

    with pytest.raises(FeedFetchError, match="InvalidResponse"):
        client.fetch_jobs(JOBS_URL)


def test_kariera_keeps_an_explicit_status_filter() -> None:
    endpoint, filters = query_url(f"{JOBS_URL}?status=expired&limit=5")

    assert endpoint == JOBS_URL
    assert filters == [("status", "expired")]


@pytest.mark.parametrize(
    "url",
    [
        "http://kariera.mk/api/v1/jobs",
        "https://evil.example/api/v1/jobs",
        "https://kariera.mk/api/v1/companies",
        "https://kariera.mk:8443/api/v1/jobs",
        "https://user@kariera.mk/api/v1/jobs",
        "https://kariera.mk/api/v1/jobs#top",
    ],
)
def test_kariera_only_fetches_job_endpoints(url: str) -> None:
    with pytest.raises(FeedFetchError, match="InvalidUrl"):
        query_url(url)
