import json
from collections.abc import Iterator
from types import TracebackType

import pytest

from rss2discord.fetch_errors import FeedFetchError
from rss2discord.providers.job_cards import salary_text
from rss2discord.providers.vrabotuvanje.bounds import (
    MAX_VRABOTUVANJE_PAGES,
    VRABOTUVANJE_COLOR,
    VRABOTUVANJE_SEARCH_URL,
)
from rss2discord.providers.vrabotuvanje.catalog import (
    VrabotuvanjeClient,
    search_filters,
)
from rss2discord.providers.vrabotuvanje.strategy import VrabotuvanjeStrategy
from rss2discord.transports import paced_scan

JsonObject = dict[str, object]
LISTING_URL = "https://www.vrabotuvanje.com.mk/rabotni-mesta"
FIRST_ID = "c7072891-f954-11f1-b33d-022a7f4ce407"
SECOND_ID = "e8a136b5-f956-11f1-b33d-022a7f4ce407"
THIRD_ID = "2d96fe98-f955-11f1-b33d-022a7f4ce407"


def job(
    job_id: str,
    published: str = "2026-12-18T09:52:40.000Z",
    **overrides: object,
) -> JsonObject:
    values: JsonObject = {
        "id": job_id,
        "title": "Billing DevOps Engineer",
        "isActive": True,
        "slug": "billing-devops-engineer",
        "publishedAt": published,
        "endsAt": "2026-12-30T22:59:59.000Z",
        "location": "Скопје",
        "salary": {"from": 0, "to": 0, "currency": "mkd", "tax": None},
        "organization": {
            "id": "a760270c",
            "name": "A1 Македонија",
            "logoUrl": "https://images-preview.vrabotuvanje.com.mk/company-logo/14/1.png",
        },
    }
    values.update(overrides)
    return values


def page(*groups: list[JsonObject], total_pages: int = 1) -> bytes:
    return json.dumps(
        {
            "totalPages": total_pages,
            "items": [{"id": str(n), "jobs": jobs} for n, jobs in enumerate(groups)],
        },
    ).encode()


class FakeResponse:
    def __init__(self, content: bytes) -> None:
        self.status_code = 200
        self.headers: dict[str, str] = {}
        self._content = content

    def __enter__(self) -> FakeResponse:
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        return None

    def raise_for_status(self) -> None:
        return None

    def iter_content(self, chunk_size: int) -> Iterator[bytes]:
        del chunk_size
        yield self._content


def serve(
    monkeypatch: pytest.MonkeyPatch,
    *pages: bytes,
) -> list[tuple[str, dict[str, str]]]:
    requested: list[tuple[str, dict[str, str]]] = []
    remaining = list(pages)

    def get(url: str, *, headers: dict[str, str], **_options: object) -> FakeResponse:
        requested.append((url, headers))
        return FakeResponse(remaining.pop(0))

    monkeypatch.setattr(paced_scan.requests, "get", get)
    monkeypatch.setattr(paced_scan.PacedScan, "pause", lambda _scan, _seconds: None)
    return requested


def test_vrabotuvanje_selects_the_macedonian_tenant_and_pages_through(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    requested = serve(
        monkeypatch,
        page([job(FIRST_ID), job(SECOND_ID, "2026-12-17T08:00:00Z")], total_pages=2),
        page([job(THIRD_ID, "2026-12-19T08:00:00Z"), job(FIRST_ID)], total_pages=2),
    )
    strategy = VrabotuvanjeStrategy()

    entries, label = strategy.fetch_entries(f"{LISTING_URL}?positions=5027&page=3")

    assert label == "Vrabotuvanje.com.mk"
    assert [url for url, _ in requested] == [
        f"{VRABOTUVANJE_SEARCH_URL}?positions=5027&page=1&limit=50",
        f"{VRABOTUVANJE_SEARCH_URL}?positions=5027&page=2&limit=50",
    ]
    assert all(headers["x-app"] == "vrabotuvanje.com.mk" for _, headers in requested)
    assert [strategy.get_entry_id(item) for item in entries] == [
        SECOND_ID,
        FIRST_ID,
        THIRD_ID,
    ]


def test_vrabotuvanje_stops_at_the_page_limit(monkeypatch: pytest.MonkeyPatch) -> None:
    requested = serve(
        monkeypatch,
        *(page([job(FIRST_ID)], total_pages=99) for _ in range(MAX_VRABOTUVANJE_PAGES)),
    )

    VrabotuvanjeClient(sleep=lambda _: None).fetch_jobs(LISTING_URL)

    assert len(requested) == MAX_VRABOTUVANJE_PAGES


def test_vrabotuvanje_card(monkeypatch: pytest.MonkeyPatch) -> None:
    serve(
        monkeypatch,
        page([job(FIRST_ID, salary={"from": 30000, "to": 35000, "currency": "mkd"})]),
    )
    strategy = VrabotuvanjeStrategy()
    (item,) = strategy.fetch_entries(LISTING_URL)[0]

    data = strategy.get_entry_data(item)

    assert data.title == "Billing DevOps Engineer"
    assert data.link == (
        f"https://www.vrabotuvanje.com.mk/rabota/{FIRST_ID}/billing-devops-engineer"
    )
    assert data.timestamp == "2026-12-18T09:52:40+00:00"
    assert data.image_url == (
        "https://images-preview.vrabotuvanje.com.mk/company-logo/14/1.png"
    )
    assert data.accent_color == VRABOTUVANJE_COLOR
    assert [(metric.label, metric.value) for metric in data.source_metrics] == [
        ("Company", "A1 Македонија"),
        ("Location", "Скопје"),
        ("Salary", "30,000-35,000 MKD"),
        ("Apply by", "2026-12-30"),
    ]


def test_vrabotuvanje_anonymous_employer(monkeypatch: pytest.MonkeyPatch) -> None:
    serve(
        monkeypatch,
        page([job(FIRST_ID, organization="incognito", endsAt=None, location=None)]),
    )
    strategy = VrabotuvanjeStrategy()
    (item,) = strategy.fetch_entries(LISTING_URL)[0]

    data = strategy.get_entry_data(item)

    assert data.image_url is None
    assert data.source_metrics == ()


def test_vrabotuvanje_skips_malformed_jobs(
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    serve(
        monkeypatch,
        page([job(FIRST_ID), job("not-a-uuid"), job(SECOND_ID, slug="../admin")]),
    )

    jobs = VrabotuvanjeClient(sleep=lambda _: None).fetch_jobs(LISTING_URL)

    assert [item.id for item in jobs] == [FIRST_ID]
    assert "Skipped 2 malformed Vrabotuvanje.com.mk jobs" in caplog.text


@pytest.mark.parametrize("content", [b"not json", b"[]", b'{"items": []}'])
def test_vrabotuvanje_rejects_an_unusable_page(
    monkeypatch: pytest.MonkeyPatch,
    content: bytes,
) -> None:
    serve(monkeypatch, content)
    client = VrabotuvanjeClient(sleep=lambda _: None)

    with pytest.raises(FeedFetchError, match="InvalidResponse"):
        client.fetch_jobs(LISTING_URL)


@pytest.mark.parametrize(
    "url",
    [
        "http://www.vrabotuvanje.com.mk/rabotni-mesta",
        "https://vrabotuvanje.com.mk/rabotni-mesta",
        "https://www.vrabotuvanje.com.mk/api/proxy/jobs/search",
        "https://www.vrabotuvanje.com.mk:8443/rabotni-mesta",
        "https://user@www.vrabotuvanje.com.mk/rabotni-mesta",
        "https://www.vrabotuvanje.com.mk/rabotni-mesta#top",
    ],
)
def test_vrabotuvanje_only_accepts_listing_urls(url: str) -> None:
    with pytest.raises(FeedFetchError, match="InvalidUrl"):
        search_filters(url)


@pytest.mark.parametrize(
    ("minimum", "maximum", "currency", "expected"),
    [
        (30000, 35000, "mkd", "30,000-35,000 MKD"),
        (55000, None, "MKD", "From 55,000 MKD"),
        (0, 40000, "eur", "Up to 40,000 EUR"),
        (50000, 50000, None, "50,000"),
        (0, 0, "mkd", None),
        (None, None, None, None),
    ],
)
def test_salary_text(
    minimum: int | None,
    maximum: int | None,
    currency: str | None,
    expected: str | None,
) -> None:
    assert salary_text(minimum, maximum, currency) == expected
