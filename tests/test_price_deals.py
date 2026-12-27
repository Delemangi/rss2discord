"""Deal detection, deal-channel copies, and deal card styling."""

import sqlite3
from collections.abc import Iterator
from contextlib import closing
from dataclasses import replace
from decimal import Decimal
from pathlib import Path
from unittest.mock import Mock

import pytest
from pydantic import ValidationError

from rss2discord.configuration import AppConfig, DealsConfig, FeedConfig
from rss2discord.delivery_history import PriceHistoryRepository
from rss2discord.delivery_schema import initialize_schema
from rss2discord.delivery_store import DeliveryStore
from rss2discord.discord.card_spec import DEAL_ACCENT_COLOR
from rss2discord.discord.client import DiscordDeliveryResult
from rss2discord.discord.message import WebhookMessage
from rss2discord.models import (
    EntryData,
    PriceChangeRecord,
    PriceDirection,
    PriceHistoryContext,
    PriceSnapshot,
)
from rss2discord.price_notifications import (
    PriceNotificationDeliveryResult,
    PriceNotificationRecord,
)
from rss2discord.runtime.prices import _deals_for
from rss2discord.transports import price_monitor
from rss2discord.transports.price_monitor import delivery
from rss2discord.transports.price_monitor.deals import (
    Deal,
    as_deal,
    deal_name_key,
    find_deal,
)
from tests.discord_components_helpers import get_container, make_message

NOW = 2_000_000_000
DAY = 86_400
SOURCE_WEBHOOK = "https://discord.test/api/webhooks/1/source"
DEALS_WEBHOOK = "https://discord.test/api/webhooks/2/deals"
RULE = DealsConfig(webhook=DEALS_WEBHOOK)


def snapshot(amount: str, *, available: bool | None = True) -> PriceSnapshot:
    return PriceSnapshot(
        feed_id="shop",
        product_id="1",
        amount=Decimal(amount),
        formatted=f"{amount} MKD",
        currency="MKD",
        available=available,
    )


def context(
    *,
    usual: str | None = "10000",
    tracked_days: int | None = 60,
    is_new_low: bool = True,
    last_deal: str | None = None,
) -> PriceHistoryContext:
    return PriceHistoryContext(
        low=Decimal(6000),
        low_formatted="6000 MKD",
        high=Decimal(10000),
        high_formatted="10000 MKD",
        is_low=True,
        usual_amount=None if usual is None else Decimal(usual),
        usual_formatted=None if usual is None else f"{usual} MKD",
        tracked_days=tracked_days,
        is_new_low=is_new_low,
        last_deal_amount=None if last_deal is None else Decimal(last_deal),
    )


def drop_entry() -> EntryData:
    return EntryData(
        title="Laptop",
        link="https://shop.test/laptop",
        description="",
        author="",
        timestamp=None,
        price_direction=PriceDirection.DECREASE,
        price_change_percentage="-40.0%",
    )


def feed() -> FeedConfig:
    return FeedConfig(
        id="shop",
        url="https://shop.test/catalog",
        webhook=SOURCE_WEBHOOK,
        strategy="anhoch",
        price_check_interval=3600,
    )


# Rule -----------------------------------------------------------------------


def test_lowest_price_far_below_the_usual_price_is_a_deal() -> None:
    deal = find_deal(drop_entry(), snapshot("6000"), context(), RULE)

    assert deal is not None
    assert deal.below_usual_percentage == Decimal(40)
    assert deal.reason == (
        "40% below the usual 10000 MKD · lowest price in 60 days of tracking"
    )


@pytest.mark.parametrize(
    ("entry", "current", "history", "reason"),
    [
        (
            replace(drop_entry(), price_direction=PriceDirection.INCREASE),
            snapshot("6000"),
            context(),
            "a price rise",
        ),
        (drop_entry(), snapshot("6000", available=False), context(), "out of stock"),
        (drop_entry(), snapshot("6000"), None, "no history"),
        (
            drop_entry(),
            snapshot("6000"),
            context(is_new_low=False),
            "cheaper before",
        ),
        (drop_entry(), snapshot("6000"), context(tracked_days=29), "short history"),
        (drop_entry(), snapshot("6000"), context(tracked_days=None), "no tracking"),
        (drop_entry(), snapshot("6000"), context(usual=None), "no usual price"),
        (drop_entry(), snapshot("8000"), context(), "only 20% below usual"),
        (drop_entry(), snapshot("2000"), context(usual="2900"), "saves 900 MKD"),
        (
            drop_entry(),
            snapshot("6000"),
            context(last_deal="6900"),
            "only 900 MKD under the last posted deal",
        ),
    ],
)
def test_ordinary_drops_are_not_deals(
    entry: EntryData,
    current: PriceSnapshot,
    history: PriceHistoryContext | None,
    reason: str,
) -> None:
    assert find_deal(entry, current, history, RULE) is None, reason


def test_currency_without_a_minimum_saving_never_qualifies() -> None:
    current = replace(snapshot("6000"), currency="USD")

    assert find_deal(drop_entry(), current, context(), RULE) is None


def test_unknown_stock_does_not_block_a_deal() -> None:
    current = snapshot("6000", available=None)

    assert find_deal(drop_entry(), current, context(), RULE) is not None


# Usual price ----------------------------------------------------------------


@pytest.fixture
def connection(tmp_path: Path) -> Iterator[sqlite3.Connection]:
    with closing(sqlite3.connect(tmp_path / "state.db")) as opened:
        initialize_schema(opened)
        yield opened


def record(connection: sqlite3.Connection, amount: str, observed_at: int) -> None:
    connection.execute(
        "INSERT INTO price_history "
        "(feed_id, product_id, amount, formatted, currency, observed_at) "
        "VALUES ('shop', '1', ?, ?, 'MKD', ?)",
        (amount, f"{amount} MKD", observed_at),
    )


def load_context(
    connection: sqlite3.Connection,
    amount: str,
) -> PriceHistoryContext:
    contexts = PriceHistoryRepository(connection).load_price_history_context(
        "shop",
        {"1": snapshot(amount)},
        now=NOW,
    )
    return contexts["1"]


def test_usual_price_ignores_a_short_flash_sale(
    connection: sqlite3.Connection,
) -> None:
    record(connection, "10000", NOW - 60 * DAY)
    record(connection, "8000", NOW - 20 * DAY)
    record(connection, "10000", NOW - 19 * DAY)

    loaded = load_context(connection, "6000")

    assert loaded.usual_amount == Decimal(10000)
    assert loaded.usual_formatted == "10000 MKD"
    assert loaded.tracked_days == 60
    assert loaded.is_new_low


def test_flip_flopping_price_has_its_low_as_a_usual_price(
    connection: sqlite3.Connection,
) -> None:
    for step in range(20):
        record(connection, "10000" if step % 2 else "7000", NOW - (60 - 3 * step) * DAY)

    loaded = load_context(connection, "7000")

    assert loaded.usual_amount == Decimal(7000)
    assert find_deal(drop_entry(), snapshot("7000"), loaded, RULE) is None


def test_usual_price_skips_the_drop_already_recorded_by_the_scan(
    connection: sqlite3.Connection,
) -> None:
    record(connection, "10000", NOW - 60 * DAY)
    # A bulk scan records the new price before its outbox is delivered.
    record(connection, "6000", NOW - 3600)

    loaded = load_context(connection, "6000")

    assert loaded.usual_amount == Decimal(10000)
    assert loaded.is_new_low


def test_usual_price_needs_prior_history(connection: sqlite3.Connection) -> None:
    record(connection, "6000", NOW - 3600)

    contexts = PriceHistoryRepository(connection).load_price_history_context(
        "shop",
        {"1": snapshot("6000")},
        now=NOW,
    )

    assert "1" not in contexts or contexts["1"].usual_amount is None


def test_price_inching_below_a_posted_deal_is_not_a_new_deal(
    connection: sqlite3.Connection,
) -> None:
    record(connection, "10000", NOW - 60 * DAY)
    record(connection, "6000", NOW - 2 * DAY)
    PriceHistoryRepository(connection).record_deal_post(snapshot("6000"), NOW - 2 * DAY)

    loaded = load_context(connection, "5900")

    assert loaded.is_new_low
    assert loaded.last_deal_amount == Decimal(6000)
    assert find_deal(drop_entry(), snapshot("5900"), loaded, RULE) is None


def test_slow_slide_after_a_deal_is_posted_once_it_adds_up(
    connection: sqlite3.Connection,
) -> None:
    record(connection, "10000", NOW - 60 * DAY)
    PriceHistoryRepository(connection).record_deal_post(snapshot("6000"), NOW - 9 * DAY)
    for step, amount in enumerate(("6000", "5800", "5600", "5400", "5200")):
        record(connection, amount, NOW - (9 - step) * DAY)

    loaded = load_context(connection, "5000")

    assert loaded.last_deal_amount == Decimal(6000)
    assert find_deal(drop_entry(), snapshot("5000"), loaded, RULE) is not None


def test_returning_to_an_earlier_low_is_not_a_new_low(
    connection: sqlite3.Connection,
) -> None:
    record(connection, "10000", NOW - 60 * DAY)
    record(connection, "6000", NOW - 20 * DAY)
    record(connection, "10000", NOW - 19 * DAY)

    loaded = load_context(connection, "6000")

    assert not loaded.is_new_low


def record_extreme(
    connection: sqlite3.Connection,
    low: str,
    low_observed_at: int,
) -> None:
    connection.execute(
        "INSERT INTO price_extremes (feed_id, product_id, currency, "
        "first_observed_at, last_observed_at, low_amount, low_formatted, "
        "low_observed_at, high_amount, high_formatted, high_observed_at) "
        "VALUES ('shop', '1', 'MKD', ?, ?, ?, ?, ?, '10000', '10000 MKD', ?)",
        (NOW - 400 * DAY, NOW, low, f"{low} MKD", low_observed_at, NOW - 400 * DAY),
    )


def test_pruned_earlier_low_still_blocks_a_new_low(
    connection: sqlite3.Connection,
) -> None:
    record(connection, "10000", NOW - 60 * DAY)
    record_extreme(connection, "5000", NOW - 300 * DAY)

    assert not load_context(connection, "6000").is_new_low


def test_low_recorded_by_the_drop_itself_is_still_a_new_low(
    connection: sqlite3.Connection,
) -> None:
    record(connection, "10000", NOW - 60 * DAY)
    record(connection, "6000", NOW - 3600)
    record_extreme(connection, "6000", NOW - 3600)

    assert load_context(connection, "6000").is_new_low


# Delivery -------------------------------------------------------------------


def dependencies(
    history: PriceHistoryContext | None,
    results: list[DiscordDeliveryResult | Exception],
    *,
    deals: DealsConfig | None = RULE,
) -> Mock:
    store = Mock()
    store.load_price_history_context.return_value = (
        {} if history is None else {"1": history}
    )
    store.find_shop_offers.return_value = ()
    deps = Mock(snapshots=store)
    deps.delivery = price_monitor.PriceAlertDelivery(
        sleep=lambda _seconds: True,
        delay_between_posts=0,
        is_shutdown_requested=lambda: False,
        deals=deals,
    )
    deps.sqlite_retry_policy.execute.side_effect = lambda operation: operation()
    deps.sender.send.side_effect = results
    return deps


def deliver_inline(deps: Mock) -> price_monitor.PriceDeliveryOutcome:
    message = WebhookMessage(feed=feed(), entry=drop_entry(), source_title="Shop")
    return price_monitor.deliver_price_changes(
        [PriceChangeRecord("1", snapshot("10000"), snapshot("6000"))],
        deps,
        lambda _change: message,
        plan=price_monitor.PriceDeliveryPlan(("1",)),
    )


def sent(deps: Mock) -> list[WebhookMessage]:
    return [call.args[0] for call in deps.sender.send.call_args_list]


def test_delivered_deal_is_restyled_and_copied_to_the_deals_channel() -> None:
    deps = dependencies(context(), [DiscordDeliveryResult.DELIVERED] * 2)

    assert deliver_inline(deps) is price_monitor.PriceDeliveryOutcome.DELIVERED

    source, copy = sent(deps)
    assert source.feed.webhook == SOURCE_WEBHOOK
    assert copy.feed.webhook == DEALS_WEBHOOK
    assert source.entry.deal_reason is not None
    assert copy.entry == source.entry


def test_failed_source_delivery_sends_no_deal_copy() -> None:
    deps = dependencies(context(), [DiscordDeliveryResult.FAILED])

    assert deliver_inline(deps) is price_monitor.PriceDeliveryOutcome.FAILED

    assert len(sent(deps)) == 1


def test_failed_deal_copy_keeps_the_source_delivery(
    caplog: pytest.LogCaptureFixture,
) -> None:
    deps = dependencies(
        context(),
        [DiscordDeliveryResult.DELIVERED, DiscordDeliveryResult.FAILED],
    )

    assert deliver_inline(deps) is price_monitor.PriceDeliveryOutcome.DELIVERED

    deps.snapshots.upsert_price_snapshot.assert_called_once()
    assert "Copy from feed shop to deals failed: FAILED" in caplog.text


@pytest.mark.parametrize(
    ("history", "deals"),
    [(context(is_new_low=False), RULE), (context(), None)],
)
def test_ordinary_drop_or_disabled_deals_send_only_the_source_card(
    history: PriceHistoryContext,
    deals: DealsConfig | None,
) -> None:
    deps = dependencies(history, [DiscordDeliveryResult.DELIVERED], deals=deals)

    deliver_inline(deps)

    (source,) = sent(deps)
    assert source.entry.deal_reason is None


def outbox_record(notification_id: int, product_id: str) -> PriceNotificationRecord:
    return PriceNotificationRecord(
        notification_id=notification_id,
        feed_id="shop",
        group_id="group",
        product_id=product_id,
        title="Laptop",
        link="https://shop.test/laptop",
        previous_price="10000 MKD",
        current_price="6000 MKD",
        previous_amount=Decimal(10000),
        current_amount=Decimal(6000),
        currency="MKD",
        entry=drop_entry(),
        source_title="Shop",
        observed_at=NOW,
        attempts=0,
    )


def test_posted_deal_price_is_recorded() -> None:
    deps = dependencies(context(), [DiscordDeliveryResult.DELIVERED] * 2)

    deliver_inline(deps)

    (call,) = deps.snapshots.record_deal_post.call_args_list
    assert call.args[0].amount == Decimal(6000)


def test_failed_deal_copy_is_not_recorded() -> None:
    deps = dependencies(
        context(),
        [DiscordDeliveryResult.DELIVERED, DiscordDeliveryResult.FAILED],
    )

    deliver_inline(deps)

    deps.snapshots.record_deal_post.assert_not_called()


def test_outbox_inline_card_copies_a_deal() -> None:
    deps = dependencies(context(), [DiscordDeliveryResult.DELIVERED] * 2)

    result = delivery._deliver_inline_cards(deps, feed(), (outbox_record(1, "1"),))

    assert result is PriceNotificationDeliveryResult.DRAINED
    assert [message.feed.webhook for message in sent(deps)] == [
        SOURCE_WEBHOOK,
        DEALS_WEBHOOK,
    ]


def test_digest_copies_only_its_best_deals(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(delivery, "MAX_DIGEST_DEALS", 2)
    records = tuple(outbox_record(index, str(index)) for index in range(4))
    usual = {"0": "9000", "1": "20000", "2": "12000", "3": "7000"}
    deps = dependencies(None, [DiscordDeliveryResult.DELIVERED] * 4)
    deps.snapshots.load_price_history_context.return_value = {
        product_id: context(usual=amount) for product_id, amount in usual.items()
    }

    delivery._send_digest_deals(deps, feed(), records)

    copies = sent(deps)
    assert [message.feed.webhook for message in copies] == [DEALS_WEBHOOK] * 2
    assert [message.entry.deal_reason for message in copies] == [
        "70% below the usual 20000 MKD · lowest price in 60 days of tracking",
        "50% below the usual 12000 MKD · lowest price in 60 days of tracking",
    ]


# Card -----------------------------------------------------------------------


def test_deal_card_is_gold_with_a_reason_badge() -> None:
    message = make_message(entry=drop_entry())
    deal = Deal(
        reason="40% below the usual 10000 MKD",
        below_usual_percentage=Decimal(40),
    )

    container = get_container(as_deal(message, deal))

    assert container["accent_color"] == DEAL_ACCENT_COLOR
    rendered = str(container["components"])
    assert "🔥 **40% below the usual 10.000 ден.**" in rendered
    assert "Great deal: " in rendered
    assert "Price drop: " not in rendered


# Configuration --------------------------------------------------------------


def app_config(deals: dict[str, object]) -> AppConfig:
    return AppConfig.model_validate(
        {
            "webhooks": {"deals": DEALS_WEBHOOK},
            "deals": deals,
            "feeds": [
                {
                    "id": "shop",
                    "url": "https://shop.test/catalog",
                    "webhook": SOURCE_WEBHOOK,
                },
            ],
        },
    )


def test_deals_webhook_ref_resolves_from_named_webhooks() -> None:
    config = app_config({"webhook_ref": "deals", "exclude_feeds": ["shop"]})

    assert config.deals is not None
    assert config.deals.webhook == DEALS_WEBHOOK
    assert _deals_for(config.feeds[0], config.deals) is None


def test_feeds_get_the_deal_rule_unless_excluded() -> None:
    config = app_config({"webhook_ref": "deals"})

    assert _deals_for(config.feeds[0], config.deals) is config.deals


@pytest.mark.parametrize(
    ("deals", "message"),
    [
        ({"webhook_ref": "missing"}, "unknown webhook_ref: missing"),
        (
            {"webhook_ref": "deals", "webhook": DEALS_WEBHOOK},
            "deals must set only one of webhook or webhook_ref",
        ),
        (
            {"webhook_ref": "deals", "exclude_feeds": ["nope"]},
            "deals exclude_feeds lists unknown feeds: nope",
        ),
    ],
)
def test_invalid_deals_config_is_rejected(
    deals: dict[str, object],
    message: str,
) -> None:
    with pytest.raises(ValidationError, match=message):
        app_config(deals)


def test_min_savings_currencies_are_case_insensitive() -> None:
    rule = DealsConfig(webhook=DEALS_WEBHOOK, min_savings={"mkd": Decimal(500)})

    assert rule.min_savings == {"MKD": Decimal(500)}


def test_deal_copy_error_does_not_fail_the_delivered_card(
    caplog: pytest.LogCaptureFixture,
) -> None:
    deps = dependencies(
        context(),
        [DiscordDeliveryResult.DELIVERED, RuntimeError("boom")],
    )

    assert deliver_inline(deps) is price_monitor.PriceDeliveryOutcome.DELIVERED
    assert "Copy from feed shop to deals failed" in caplog.text


def test_digest_deal_error_keeps_the_digest_delivered(
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    def explode(*_args: object) -> None:
        raise sqlite3.OperationalError("busy")

    monkeypatch.setattr(delivery, "_send_digest_deals", explode)
    monkeypatch.setattr(delivery, "build_digest_messages", lambda *_a, **_k: [])
    deps = dependencies(None, [])

    result = delivery._deliver_digest(deps, feed(), (outbox_record(1, "1"),))

    assert result is PriceNotificationDeliveryResult.DRAINED
    assert "Deal copies for feed shop failed" in caplog.text


# Repeats across variants and shops ------------------------------------------


@pytest.mark.parametrize(
    "title",
    [
        "HyperX Pulsefire Haste 2 Core Wireless Black",
        "HyperX Pulsefire Haste 2 Core Wireless Gaming Mouse – White",
        "Mouse HyperX Pulsefire Haste 2 Core Wireless White",
    ],
)
def test_colour_variants_and_shops_share_a_deal_name(title: str) -> None:
    assert deal_name_key(title) == deal_name_key(
        "HyperX Pulsefire Haste 2 Core Wireless White",
    )


def test_different_models_keep_different_deal_names() -> None:
    assert deal_name_key("Apple iPhone 16 128GB Black") != deal_name_key(
        "Apple iPhone 16 Pro 128GB Black",
    )


def test_suspiciously_deep_drop_is_flagged_as_a_possible_error() -> None:
    deal = find_deal(drop_entry(), snapshot("1500"), context(), RULE)

    assert deal is not None
    assert deal.reason.startswith("Possible pricing error · 85% below the usual")


def stored_dependencies(
    tmp_path: Path,
    results: list[DiscordDeliveryResult | Exception],
) -> tuple[Mock, DeliveryStore]:
    store = DeliveryStore(tmp_path / "state.db")
    deps = dependencies(context(), results)
    deps.snapshots.recent_deal_title.side_effect = store.recent_deal_title
    deps.snapshots.record_deal_title.side_effect = store.record_deal_title
    return deps, store


def deliver_titled(deps: Mock, title: str, amount: str) -> None:
    entry = replace(drop_entry(), title=title)
    message = WebhookMessage(feed=feed(), entry=entry, source_title="Shop")
    price_monitor.deliver_price_changes(
        [PriceChangeRecord("1", snapshot("10000"), snapshot(amount))],
        deps,
        lambda _change: message,
        plan=price_monitor.PriceDeliveryPlan(("1",)),
    )


def test_second_colour_of_a_posted_deal_is_not_copied(tmp_path: Path) -> None:
    deps, store = stored_dependencies(tmp_path, [DiscordDeliveryResult.DELIVERED] * 3)
    with store:
        deliver_titled(deps, "HyperX Pulsefire Haste 2 Core Wireless Black", "6000")
        deliver_titled(deps, "HyperX Pulsefire Haste 2 Core Wireless White", "6000")

    webhooks = [message.feed.webhook for message in sent(deps)]
    assert webhooks == [SOURCE_WEBHOOK, DEALS_WEBHOOK, SOURCE_WEBHOOK]


def test_cheaper_copy_of_a_posted_deal_is_still_copied(tmp_path: Path) -> None:
    deps, store = stored_dependencies(tmp_path, [DiscordDeliveryResult.DELIVERED] * 4)
    with store:
        deliver_titled(deps, "HyperX Pulsefire Haste 2 Core Wireless Black", "6000")
        deliver_titled(deps, "HyperX Pulsefire Haste 2 Core Wireless White", "5500")

    assert [message.feed.webhook for message in sent(deps)].count(DEALS_WEBHOOK) == 2


def test_names_without_a_model_number_are_never_merged() -> None:
    assert deal_name_key("Blue Yeti") == ""
    assert deal_name_key("Razer Kraken Headset") == ""


def test_old_deal_names_are_pruned(tmp_path: Path) -> None:
    with DeliveryStore(tmp_path / "state.db") as store:
        store.record_deal_title("a 1 b", snapshot("6000"), NOW - 8 * DAY)
        store.record_deal_title("c 2 d", snapshot("6000"), NOW)

        assert store.recent_deal_title("a 1 b", "MKD", since=0) is None
        assert store.recent_deal_title("c 2 d", "MKD", since=0) == Decimal(6000)
