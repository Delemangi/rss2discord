"""Watchlist matching, copies, and configuration evidence."""

from dataclasses import replace
from pathlib import Path
from unittest.mock import Mock

import pytest
from pydantic import ValidationError

from rss2discord.configuration import AppConfig, FeedConfig, WatchlistConfig
from rss2discord.delivery_store import DeliveryStore
from rss2discord.discord.client import DiscordDeliveryResult
from rss2discord.discord.message import WebhookMessage, _render_payload
from rss2discord.models import EntryData, PriceDirection, SourceMetric
from rss2discord.transports.price_monitor import delivery
from rss2discord.watchlist import find_watched_item, send_watchlist_copy
from tests.app_helpers import FakeEntry, FakeSender, FakeStrategy, make_app, make_entry
from tests.test_price_deals import (
    PriceChangeRecord,
    dependencies,
    outbox_record,
    price_monitor,
    snapshot,
)

SOURCE_WEBHOOK = "https://discord.test/shop"
WATCHLIST_WEBHOOK = "https://discord.test/watchlist"
USER_ID = "123456789012345678"
WATCHLIST = WatchlistConfig.model_validate(
    {
        "webhook": WATCHLIST_WEBHOOK,
        "mention_user_id": USER_ID,
        "items": [
            {
                "name": "RTX 5090",
                "match": "5090",
                "exclude": ["Broken"],
                "min_price_mkd": 60_000,
            },
        ],
    },
)


def feed(strategy: str = "setec") -> FeedConfig:
    return FeedConfig.model_validate(
        {
            "id": "shop",
            "url": "https://shop.test/",
            "webhook": SOURCE_WEBHOOK,
            "strategy": strategy,
        },
    )


def entry(
    title: str = "RTX 5090",
    price: str | None = "150.000 ден.",
    direction: PriceDirection | None = None,
) -> EntryData:
    return replace(
        make_entry("a").data,
        title=title,
        source_metrics=(SourceMetric("Price", price),) if price is not None else (),
        price_direction=direction,
    )


def message(data: EntryData) -> WebhookMessage:
    return WebhookMessage(feed=feed(), entry=data, source_title="Shop")


@pytest.mark.parametrize(
    ("title", "price"),
    [
        ("5090 Founders Edition", "2.500 €"),
        ("GPU GeForce RTX™ 5090 ROG ASTRAL", "150.000 ден."),
        ("ASUS ROG-ASTRAL-RTX5090-O32G-GAMING", "575.999,00 MKD"),
        ("Laptop gaming ASUS, 32GB, RTX 5090", "4,899.50 €"),
        ("Laptop Dream Machines RX5090-16PL26", "4 049,50 EUR"),
    ],
)
def test_offers_of_a_watched_item_match(title: str, price: str) -> None:
    assert find_watched_item(feed(), entry(title, price), WATCHLIST) is not None


@pytest.mark.parametrize(
    ("title", "price"),
    [
        ("Bllok uji Bitspower GeForce RTX 5090 ROG ASTRAL", "359.50 €"),
        ("Bлок за вода Alphacool RTX 5090", "21.890,00 MKD."),
        ("Adapter IDE në SATA Delock 65090", "150.000 ден."),
        ("HDMI кабел Nedis CVGB35090BK10", "150.000 ден."),
        ("Case 50901", "150.000 ден."),
        ("RTX 5080", "150.000 ден."),
        ("BROKEN RTX 5090", "150.000 ден."),
        ("RTX 5090 connectors are melting again", None),
    ],
)
def test_accessories_articles_and_other_numbers_do_not_match(
    title: str,
    price: str | None,
) -> None:
    assert find_watched_item(feed(), entry(title, price), WATCHLIST) is None


def test_excluded_feeds_are_never_copied() -> None:
    watchlist = WATCHLIST.model_copy(update={"exclude_feeds": ("shop",)})
    sender = Mock()

    copied = send_watchlist_copy(
        message(entry()),
        watchlist,
        sender,
        lambda _seconds: False,
    )

    assert not copied
    assert sender.mock_calls == []


def test_excluded_feeds_must_exist() -> None:
    config = {
        "feeds": [feed().model_dump()],
        "watchlist": {**WATCHLIST.model_dump(), "exclude_feeds": ["nope"]},
    }

    with pytest.raises(
        ValidationError,
        match="watchlist exclude_feeds lists unknown feeds: nope",
    ):
        AppConfig.model_validate(config)


@pytest.mark.parametrize("price", [None, "1 €", "По договор"])
def test_marketplace_ads_match_without_a_real_price(price: str | None) -> None:
    ad = entry("5090 Founders Edition", price)

    assert find_watched_item(feed("reklama5"), ad, WATCHLIST) is not None
    assert find_watched_item(feed("rss"), ad, WATCHLIST) is None


def test_only_price_rises_are_skipped() -> None:
    drop = entry(direction=PriceDirection.DECREASE)
    rise = entry(direction=PriceDirection.INCREASE)

    assert find_watched_item(feed(), drop, WATCHLIST) is not None
    assert find_watched_item(feed(), rise, WATCHLIST) is None


@pytest.mark.parametrize(
    ("change", "restocked", "copied"),
    [
        ("-9.9%", False, False),
        ("-10.0%", False, True),
        ("-35.2%", False, True),
        ("-1.0%", True, True),
        (None, False, True),
    ],
)
def test_small_price_drops_can_be_skipped(
    change: str | None,
    restocked: bool,
    copied: bool,
) -> None:
    item = WATCHLIST.items[0].model_copy(update={"min_price_drop_percentage": 10})
    watchlist = WATCHLIST.model_copy(update={"items": (item,)})
    offer = replace(entry(), price_change_percentage=change, restocked=restocked)

    assert (find_watched_item(feed(), offer, watchlist) is not None) is copied
    assert find_watched_item(feed(), offer, WATCHLIST) is not None


def test_item_can_have_several_names() -> None:
    item = WATCHLIST.items[0].model_copy(update={"match": ("7800X3D", "DDR5")})
    watchlist = WATCHLIST.model_copy(update={"items": (item,)})

    for title in ("Ryzen 7 7800x3d PC", "Core i7 32GB DDR5"):
        offer = replace(entry(), title=title)
        assert find_watched_item(feed(), offer, watchlist) is not None
    other = replace(entry(), title="Core i7 32GB DDR4")
    assert find_watched_item(feed(), other, watchlist) is None


@pytest.mark.parametrize("search_description", [True, False])
def test_description_is_searched_only_when_asked(search_description: bool) -> None:
    item = WATCHLIST.items[0].model_copy(
        update={
            "match": "DDR5",
            "exclude": ("wanted",),
            "match_description": search_description,
        },
    )
    watchlist = WATCHLIST.model_copy(update={"items": (item,)})
    offer = replace(entry(), title="Gaming PC", description="32GB DDR5")
    wanted = replace(offer, description="Wanted: 32GB DDR5")

    found = find_watched_item(feed(), offer, watchlist)
    assert (found is not None) is search_description
    assert find_watched_item(feed(), wanted, watchlist) is None


@pytest.mark.parametrize(
    ("strategy", "resale", "copied"),
    [
        ("reklama5", False, True),
        ("itmk_oglasnik", False, True),
        ("anhoch", False, False),
        ("anhoch", True, True),
    ],
)
def test_item_can_be_limited_to_resold_goods(
    strategy: str,
    resale: bool,
    copied: bool,
) -> None:
    item = WATCHLIST.items[0].model_copy(update={"marketplaces_only": True})
    watchlist = WATCHLIST.model_copy(update={"items": (item,)})
    source = feed().model_copy(update={"strategy": strategy, "resale": resale})

    assert (find_watched_item(source, entry(), watchlist) is not None) is copied


def test_copy_pings_only_the_configured_user() -> None:
    sender = Mock()
    sender.send.return_value = DiscordDeliveryResult.DELIVERED

    assert send_watchlist_copy(message(entry()), WATCHLIST, sender, lambda _s: True)

    copy = sender.send.call_args.args[0]
    payload = _render_payload(copy, copy.entry, None)
    components = payload["components"]
    assert copy.feed.webhook == WATCHLIST_WEBHOOK
    assert payload["allowed_mentions"] == {"parse": [], "users": [USER_ID]}
    assert isinstance(components, list)
    assert components[0] == {"type": 10, "content": f"<@{USER_ID}>"}
    source = _render_payload(message(entry()), entry(), None)
    assert source["allowed_mentions"] == {"parse": []}


@pytest.mark.parametrize(
    "outcome",
    [DiscordDeliveryResult.FAILED, RuntimeError("boom")],
)
def test_failed_copy_does_not_raise(outcome: DiscordDeliveryResult | Exception) -> None:
    sender = Mock()
    sender.send.side_effect = [outcome]

    assert send_watchlist_copy(message(entry()), WATCHLIST, sender, lambda _s: True)


@pytest.mark.parametrize("threshold", [100, 1])
def test_new_products_are_copied_from_cards_and_digests(
    tmp_path: Path,
    threshold: int,
) -> None:
    # Given
    source = feed().model_copy(
        update={"strategy": "rss", "digest_threshold": threshold},
    )
    wanted = replace(make_entry("wanted"), data=entry())
    other = replace(make_entry("other"), data=entry("RTX 5080"))
    entries: list[FakeEntry] = [other, wanted]
    sender = FakeSender([True] * 3)

    # When
    with DeliveryStore(tmp_path / "state.db") as store:
        app = make_app(store, sender, FakeStrategy(entries), (source,))
        app._discovery._config = app._config.model_copy(
            update={"watchlist": WATCHLIST},
        )
        app.process_feed(source)

    # Then
    copies = [m for m in sender.messages if m.feed.webhook == WATCHLIST_WEBHOOK]
    assert [copy.entry.title for copy in copies] == ["RTX 5090"]


def test_price_drops_are_copied_from_cards_and_digests() -> None:
    # Given
    drop = entry(direction=PriceDirection.DECREASE)
    records = tuple(
        replace(outbox_record(index, str(index)), entry=data)
        for index, data in enumerate((entry("RTX 5080"), drop))
    )

    def run(deliver: str) -> list[str]:
        deps = dependencies(None, [DiscordDeliveryResult.DELIVERED] * 3, deals=None)
        deps.delivery = replace(deps.delivery, watchlist=WATCHLIST)
        if deliver == "digest":
            delivery._deliver_digest(deps, feed(), records)
        elif deliver == "outbox":
            delivery._deliver_inline_cards(deps, feed(), records)
        else:
            price_monitor.deliver_price_changes(
                [PriceChangeRecord("1", snapshot("200000"), snapshot("150000"))],
                deps,
                lambda _change: message(drop),
                plan=price_monitor.PriceDeliveryPlan(("1",)),
            )
        return [
            call.args[0].entry.title
            for call in deps.sender.send.call_args_list
            if call.args[0].feed.webhook == WATCHLIST_WEBHOOK
        ]

    # When / Then
    for deliver in ("digest", "outbox", "inline"):
        assert run(deliver) == ["RTX 5090"]


def test_watchlist_webhook_ref_resolves_from_named_webhooks() -> None:
    config = AppConfig.model_validate(
        {
            "webhooks": {"watchlist": WATCHLIST_WEBHOOK},
            "watchlist": {
                "webhook_ref": "watchlist",
                "items": [{"name": "RTX 5090", "match": "5090"}],
            },
        },
    )

    assert config.watchlist is not None
    assert config.watchlist.webhook == WATCHLIST_WEBHOOK


@pytest.mark.parametrize(
    "change",
    [{"items": []}, {"mention_user_id": "@everyone"}],
)
def test_invalid_watchlist_is_rejected(change: dict[str, object]) -> None:
    values = {**WATCHLIST.model_dump(), **change}

    with pytest.raises(ValidationError):
        WatchlistConfig.model_validate(values)
