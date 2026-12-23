from datetime import UTC, datetime
from decimal import Decimal

import pytest

from rss2discord.models import SourceMetric
from rss2discord.providers.gjirafa50.catalog import Gjirafa50CatalogClient
from rss2discord.providers.gjirafa50.models import Gjirafa50Product
from rss2discord.providers.gjirafa50.strategy import Gjirafa50Strategy


def test_gjirafa50_strategy_maps_product_to_entry() -> None:
    # Given
    product = Gjirafa50Product(
        id=42,
        title="Laptop",
        link="https://gjirafa50.mk/laptop",
        image_url="https://50cdn.gjirafamall.tech/laptop.jpg",
        price=Decimal("13990.00"),
        currency="MKD",
        formatted_price="13.990 MKD.",
        observed_at=datetime(2026, 8, 5, 12, tzinfo=UTC),
    )

    # When
    entry = Gjirafa50Strategy().get_entry_data(product)

    # Then
    assert Gjirafa50Strategy().get_entry_id(product) == "42"
    assert entry.title == "Laptop"
    assert entry.link == "https://gjirafa50.mk/laptop"
    assert entry.timestamp == "2026-08-05T12:00:00+00:00"
    assert entry.source_metrics == (SourceMetric("Price", "13.990 MKD."),)


def test_gjirafa50_strategy_reads_back_to_the_scan_before_last_per_shop(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    known: list[tuple[str, int | None]] = []
    newest = iter((42, 52, 62, 72, 7))

    def fetch(
        _client: Gjirafa50CatalogClient,
        url: str,
        *,
        newest_known_id: int | None,
        **_options: object,
    ) -> tuple[Gjirafa50Product, ...]:
        known.append((url, newest_known_id))
        return (
            Gjirafa50Product(
                id=next(newest),
                title="Laptop",
                link="https://gjirafa50.mk/laptop",
                image_url=None,
                price=Decimal(1),
                currency="MKD",
                formatted_price="1 MKD.",
                observed_at=datetime(2026, 12, 23, tzinfo=UTC),
            ),
        )

    monkeypatch.setattr(Gjirafa50CatalogClient, "fetch_latest_products", fetch)
    strategy = Gjirafa50Strategy()

    for url in ("https://a.example/",) * 4 + ("https://b.example/",):
        strategy.fetch_entries(url)

    assert known == [
        ("https://a.example/", None),
        ("https://a.example/", 42),
        ("https://a.example/", 42),
        ("https://a.example/", 52),
        ("https://b.example/", None),
    ]
