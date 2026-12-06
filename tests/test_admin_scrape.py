import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from rss2discord import admin
from rss2discord.admin import main
from rss2discord.delivery_store import DeliveryStore
from rss2discord.models import EntryData, EntryId, SourceMetric


class _Strategy:
    seed_existing_on_first_fetch = True

    def fetch_entries(self, url: str) -> tuple[list[object], str]:
        assert url == "https://example.test/feed"
        return [object()], "Example Source"

    def get_entry_id(self, entry: object) -> EntryId:
        del entry
        return EntryId("entry-1")

    def get_entry_data(self, entry: object) -> EntryData:
        del entry
        return EntryData(
            title="Example entry",
            link="https://example.test/item",
            description="",
            author="",
            timestamp="2026-12-05T23:00:00+00:00",
            categories=("News",),
            image_url="https://example.test/image.jpg",
            source_metrics=(SourceMetric("Price", "100 MKD"),),
        )


def _feed() -> SimpleNamespace:
    return SimpleNamespace(
        id="demo",
        url="https://example.test/feed",
        strategy="demo",
        seed_existing_on_first_fetch=False,
    )


def _patch_scrape(monkeypatch: pytest.MonkeyPatch) -> None:
    feed = _feed()
    monkeypatch.setattr(
        admin,
        "load_config",
        lambda _path: SimpleNamespace(feeds=(feed,)),
    )
    monkeypatch.setattr(
        admin,
        "build_discovery_strategy",
        lambda _name, **_kwargs: _Strategy(),
    )


def test_admin_scrape_json_does_not_create_state_database(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _patch_scrape(monkeypatch)
    database = tmp_path / "state.db"

    assert (
        main(
            [
                "--database",
                str(database),
                "--config",
                str(tmp_path / "config.yaml"),
                "scrape",
                "--feed",
                "demo",
                "--json",
            ],
        )
        == 0
    )

    report = json.loads(capsys.readouterr().out)
    assert report["feed"] == "demo"
    assert report["strategy"] == "demo"
    assert report["source_title"] == "Example Source"
    assert report["entries_total"] == 1
    assert report["entries_shown"] == 1
    assert report["initialized"] is None
    assert report["seed_existing_on_first_fetch"] is True
    assert report["fetch_retries"] == []
    assert report["entries"] == [
        {
            "id": "entry-1",
            "delivered": None,
            "title": "Example entry",
            "link": "https://example.test/item",
            "timestamp": "2026-12-05T23:00:00+00:00",
            "categories": ["News"],
            "image_url": "https://example.test/image.jpg",
            "source_metrics": [{"label": "Price", "value": "100 MKD"}],
        },
    ]
    assert not database.exists()


def test_admin_scrape_reports_database_state(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _patch_scrape(monkeypatch)
    database = tmp_path / "state.db"
    with DeliveryStore(database) as store:
        assert store.seed_feed("demo", ("entry-1",))
        store.mark_delivered("demo", "entry-1")

    assert (
        main(
            [
                "--database",
                str(database),
                "scrape",
                "--feed",
                "demo",
                "--json",
            ],
        )
        == 0
    )

    report = json.loads(capsys.readouterr().out)
    assert report["initialized"] is True
    assert report["entries"][0]["delivered"] is True


def test_admin_scrape_prints_human_summary(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _patch_scrape(monkeypatch)

    assert (
        main(
            [
                "--database",
                str(tmp_path / "state.db"),
                "scrape",
                "--feed",
                "demo",
                "--limit",
                "1",
            ],
        )
        == 0
    )

    output = capsys.readouterr().out
    assert "Feed: demo (demo)" in output
    assert "Entries: 1 total, showing 1" in output
    assert "1. entry-1 delivered=unknown | Example entry" in output
    assert "Price=100 MKD" in output


def test_admin_scrape_rejects_unknown_feed(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        admin,
        "load_config",
        lambda _path: SimpleNamespace(feeds=()),
    )

    assert (
        main(
            [
                "--database",
                str(tmp_path / "state.db"),
                "scrape",
                "--feed",
                "missing",
            ],
        )
        == 2
    )
    assert "Feed not found: missing" in capsys.readouterr().out


def test_admin_scrape_reports_entry_errors_and_keeps_going(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _patch_scrape(monkeypatch)

    class PartiallyBrokenStrategy(_Strategy):
        def fetch_entries(self, url: str) -> tuple[list[object], str]:
            del url
            return ["ok", "bad"], "Example Source"

        def get_entry_id(self, entry: object) -> EntryId:
            return EntryId(str(entry))

        def get_entry_data(self, entry: object) -> EntryData:
            if entry == "bad":
                raise ValueError("bad entry")
            return super().get_entry_data(entry)

    monkeypatch.setattr(
        admin,
        "build_discovery_strategy",
        lambda _name, **_kwargs: PartiallyBrokenStrategy(),
    )

    assert (
        main(
            [
                "--database",
                str(tmp_path / "state.db"),
                "scrape",
                "--feed",
                "demo",
                "--json",
            ],
        )
        == 0
    )

    report = json.loads(capsys.readouterr().out)
    assert report["entries"][0]["title"] == "Example entry"
    assert report["entries"][1]["id"] == "bad"
    assert report["entries"][1]["error"] == "ValueError"


def test_admin_scrape_rejects_price_only_strategy(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _patch_scrape(monkeypatch)
    monkeypatch.setattr(
        admin,
        "build_discovery_strategy",
        lambda _name, **_kwargs: None,
    )

    assert (
        main(
            [
                "--database",
                str(tmp_path / "state.db"),
                "scrape",
                "--feed",
                "demo",
            ],
        )
        == 2
    )
    assert "has no discovery scraper" in capsys.readouterr().out
