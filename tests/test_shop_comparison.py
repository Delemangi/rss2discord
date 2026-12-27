"""Matching a product between shops and showing where it is cheaper."""

import sqlite3
from collections.abc import Iterator
from dataclasses import replace
from decimal import Decimal
from pathlib import Path

import pytest

from rss2discord.delivery_schema import initialize_schema
from rss2discord.delivery_store import DeliveryStore
from rss2discord.discord.client import DiscordDeliveryResult
from rss2discord.discord.message import WebhookMessage
from rss2discord.models import (
    EntryData,
    PriceChangeRecord,
    PriceSnapshot,
    ShopOffer,
    ShopProduct,
)
from rss2discord.product_matching import is_same_product, product_codes
from rss2discord.transports import price_monitor
from rss2discord.transports.price_monitor.shops import record_new_shop_products
from tests.discord_components_helpers import get_text_display_contents, make_message
from tests.test_price_deals import dependencies

MONITOR = "ASUS TUF Gaming VG27VQ3B 27 inch"


def snapshot(
    feed_id: str,
    amount: int,
    *,
    product_id: str = "1",
    currency: str = "MKD",
    available: bool | None = None,
) -> PriceSnapshot:
    return PriceSnapshot(
        feed_id=feed_id,
        product_id=product_id,
        amount=Decimal(amount),
        formatted=f"{amount} ден.",
        currency=currency,
        available=available,
    )


@pytest.fixture
def store(tmp_path: Path) -> Iterator[DeliveryStore]:
    with DeliveryStore(tmp_path / "state.db") as opened:
        yield opened


def stock(store: DeliveryStore, price: PriceSnapshot, title: str, shop: str) -> None:
    store.upsert_price_snapshot(price)
    link = f"https://www.{shop}/p/{price.product_id}"
    store.record_shop_products(
        price.feed_id,
        [ShopProduct(price.product_id, title, link)],
    )


def find(store: DeliveryStore, amount: int = 9000) -> list[tuple[str, int]]:
    product = ShopProduct("1", MONITOR, "https://own.mk/p/1")
    offers = store.find_shop_offers(product, snapshot("own", amount))
    return [(offer.shop, int(offer.difference)) for offer in offers]


@pytest.mark.parametrize(
    ("title", "other"),
    [
        ("Монитор ASUS VG27VQ3B — 27-инчен, VA", 'ASUS 27" VG27VQ3B Full HD'),
        ("LC-POWER Ладилник Cosmo LC-CC85", "Ладилник LC-Power LC-CC-85 — 80 мм"),
        ("ASUS PRIME B760M-K D4", "Матична плоча ASUS Prime B760M-K D4 – Intel"),
        ("Лаптоп ASUS FX608JMI-TU271", "ASUS TUF FX608JMI-TU271 16 GB, 512 GB SSD"),
        ("Kingston XS1000 1TB SSD", "SSD Kingston XS1000, 1 TB, USB 3.2"),
    ],
)
def test_one_product_named_by_two_shops_matches(title: str, other: str) -> None:
    assert is_same_product(title, other)
    assert is_same_product(other, title)


@pytest.mark.parametrize(
    ("title", "other"),
    [
        ("ASUS TUF A520M-PLUS II", "Asus TUF A520M-PLUS WIFI"),
        ("ASUS PRIME B760M-K", "ASUS PRIME B760M-K D4"),
        ("Kingston XS1000 1TB SSD", "Kingston XS1000 2TB SSD"),
        ("Лаптоп DELL Pro PC16250", "Dell Pro PC16250, 16GB RAM, 512GB SSD"),
        ("Тонер Brother TN-3610", "Tонер Tiom TN3610"),
        ("PRISM HP 963XL 3JA27AE патрон", "HP 963XL 3JA27AE"),
        ("Samsung VCA-VH4100 filter", "Filter for Samsung VCA-VH4100"),
        ("Verbatim CR2450", "Литиумска батерија Varta CR2450"),
        ("[OUTLET] Sony MDR-ZX310APW", "Sony MDR-ZX310APW"),
        ("Samsung Galaxy S26 12GB/256GB", "Samsung Galaxy S26 Ultra 12GB/256GB"),
    ],
)
def test_similar_products_do_not_match(title: str, other: str) -> None:
    assert not is_same_product(title, other)


@pytest.mark.parametrize(
    "title",
    [
        "TP-Link AX3000 WiFi 6 router 1000Mbps 2.4GHz",
        "Laptop Ryzen 7 8845HS RTX5060 16GB/512GB 1920x1080 165Hz",
        "Wheel PC/PS3/PS4/XBOX",
        "Jabra Evolve2 30 SE",
        "Lenovo LOQ 15AHP10",
    ],
)
def test_specifications_are_not_model_numbers(title: str) -> None:
    assert product_codes(title) == frozenset()


def test_offers_are_the_cheapest_per_shop(store: DeliveryStore) -> None:
    stock(store, snapshot("a", 9500), MONITOR, "a.mk")
    stock(store, snapshot("b", 8500), MONITOR, "b.mk")
    stock(store, snapshot("b", 8000, product_id="2"), MONITOR, "b.mk")
    stock(store, snapshot("own-2", 7000), MONITOR, "own.mk")

    assert find(store) == [("b.mk", -1000), ("a.mk", 500)]


def test_unusable_offers_are_ignored(store: DeliveryStore) -> None:
    stock(store, snapshot("gone", 8000, available=False), MONITOR, "gone.mk")
    stock(store, snapshot("euro", 8000, currency="EUR"), MONITOR, "euro.mk")
    stock(store, snapshot("stand", 1000), MONITOR, "stand.mk")
    stock(store, snapshot("old", 8000), MONITOR, "old.mk")
    with sqlite3.connect(store.database_path) as connection:
        connection.execute(
            "UPDATE price_snapshots SET last_seen_at = 1 WHERE feed_id = 'old'",
        )
    connection.close()

    assert find(store) == []


def test_a_code_on_many_products_is_not_a_model_number(store: DeliveryStore) -> None:
    for number in range(7):
        stock(store, snapshot("a", 9000, product_id=str(number)), MONITOR, "a.mk")

    assert find(store) == []


def test_names_are_replaced_and_pruned_with_their_price(store: DeliveryStore) -> None:
    stock(store, snapshot("a", 8000), "ASUS XG27ACMEG", "a.mk")
    stock(store, snapshot("a", 8000), MONITOR, "a.mk")
    assert find(store) == [("a.mk", -1000)]

    with sqlite3.connect(store.database_path) as connection:
        connection.execute("UPDATE price_snapshots SET last_seen_at = 1")
    connection.close()
    store.prune_old_records(retention_days=30)

    assert store.known_shop_products("a") == frozenset()


def test_existing_alerts_name_products_on_upgrade(tmp_path: Path) -> None:
    path = tmp_path / "state.db"
    with DeliveryStore(path) as store:
        stock(store, snapshot("setec", 8000), "x", "setec.mk")
    connection = sqlite3.connect(path)
    connection.execute("DROP TABLE shop_products")
    connection.execute("DROP TABLE shop_product_codes")
    connection.execute(
        "INSERT INTO price_notifications (feed_id, group_id, product_id, title, "
        "link, current_price, currency, entry_json, source_title, observed_at) "
        "VALUES ('setec', 'g', '1', ?, 'https://setec.mk/p', '1', 'MKD', '{}', "
        "'Setec', 1)",
        (MONITOR,),
    )
    connection.commit()
    initialize_schema(connection)
    connection.close()

    with DeliveryStore(path) as store:
        assert find(store) == [("setec.mk", -1000)]


def test_scan_records_only_new_shop_products() -> None:
    deps = dependencies(None, [])
    deps.snapshots.known_shop_products.return_value = frozenset({"1"})
    feed = make_message().feed
    entry = make_message().entry

    record_new_shop_products(
        feed,
        [snapshot("news", 1), snapshot("news", 2, product_id="2")],
        deps,
        lambda _snapshot: entry,
    )
    record_new_shop_products(
        feed.model_copy(update={"strategy": "pazar3"}),
        [snapshot("news", 1, product_id="3")],
        deps,
        lambda _snapshot: entry,
    )

    deps.snapshots.record_shop_products.assert_called_once_with(
        "news",
        (ShopProduct("2", entry.title, entry.link),),
    )


@pytest.mark.parametrize("error", [None, sqlite3.OperationalError("locked")])
def test_alert_is_sent_with_or_without_the_comparison(error: Exception | None) -> None:
    offer = ShopOffer("b.mk", "https://b.mk/p", "8000 ден.", Decimal(-1000))
    deps = dependencies(None, [DiscordDeliveryResult.DELIVERED])
    deps.snapshots.find_shop_offers.return_value = (offer,)
    deps.snapshots.find_shop_offers.side_effect = error
    message = make_message()

    outcome = price_monitor.deliver_price_changes(
        [PriceChangeRecord("1", snapshot("news", 9500), snapshot("news", 9000))],
        deps,
        lambda _change: message,
        plan=price_monitor.PriceDeliveryPlan(("1",)),
    )

    assert outcome is price_monitor.PriceDeliveryOutcome.DELIVERED
    sent: WebhookMessage = deps.sender.send.call_args.args[0]
    assert sent.entry.other_shops == ((offer,) if error is None else ())


def card_line(entry: EntryData, *offers: tuple[str, int]) -> list[str]:
    shops = tuple(
        ShopOffer(shop, f"https://{shop}/p", f"{9000 + gap} ден.", Decimal(gap))
        for shop, gap in offers
    )
    contents = get_text_display_contents(
        make_message(entry=replace(entry, other_shops=shops)),
    )
    return [text for text in contents if "https://a.mk/p" in text]


def test_card_says_where_the_product_is_cheaper() -> None:
    entry = make_message().entry

    assert card_line(entry) == []
    assert card_line(entry, ("a.mk", -500), ("b.mk", -100), ("c.mk", 10)) == [
        (
            "**Cheaper elsewhere:** [a.mk](https://a.mk/p) 8.500 ден. · "
            "[b.mk](https://b.mk/p) 8.900 ден."
        ),
    ]
    assert card_line(entry, ("a.mk", 0), ("b.mk", 10)) == [
        "**Same price:** [a.mk](https://a.mk/p)",
    ]
    assert card_line(entry, ("a.mk", 100), ("b.mk", 200)) == [
        "**Cheapest of 3 shops** · next [a.mk](https://a.mk/p) 9.100 ден.",
    ]
