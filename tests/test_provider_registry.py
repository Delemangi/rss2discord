"""Guard the single provider registry against drift from configuration."""

from functools import partial
from pathlib import Path
from typing import Any, get_args

import pytest
from pydantic import ValidationError

from rss2discord.configuration import AppConfig, FeedConfig, FeedStrategyName
from rss2discord.delivery_store import DeliveryStore
from rss2discord.discord.source_labels import source_label
from rss2discord.provider_metadata import (
    PRICE_STRATEGIES,
    STRATEGY_LABELS,
    STRATEGY_METADATA,
)
from rss2discord.providers.air_quality.strategy import AirQualityStrategy
from rss2discord.providers.ananas.prices import AnanasPriceMonitor
from rss2discord.providers.ananas.strategy import AnanasStrategy
from rss2discord.providers.anhoch.prices import AnhochPriceMonitor
from rss2discord.providers.anhoch.strategy import AnhochStrategy
from rss2discord.providers.awesome_selfhosted.strategy import AwesomeSelfhostedStrategy
from rss2discord.providers.cccenter.prices import CCCenterPriceMonitor
from rss2discord.providers.cccenter.strategy import CCCenterStrategy
from rss2discord.providers.cisa_kev.strategy import CisaKevStrategy
from rss2discord.providers.ddstore.prices import DDStorePriceMonitor
from rss2discord.providers.ddstore.strategy import DDStoreStrategy
from rss2discord.providers.ekupi.prices import EkupiPriceMonitor
from rss2discord.providers.ekupi.strategy import EkupiStrategy
from rss2discord.providers.emsc.strategy import EmscStrategy
from rss2discord.providers.fakulteti_mk.strategy import FakultetiMkStrategy
from rss2discord.providers.github_advisories.strategy import GitHubAdvisoriesStrategy
from rss2discord.providers.github_trending.strategy import GitHubTrendingStrategy
from rss2discord.providers.gjirafa50.background_monitor import (
    Gjirafa50BackgroundPriceMonitor,
)
from rss2discord.providers.gjirafa50.strategy import Gjirafa50Strategy
from rss2discord.providers.hetzner_auction.strategy import HetznerAuctionStrategy
from rss2discord.providers.hetzner_cloud.prices import HetznerCloudPriceMonitor
from rss2discord.providers.hivetec.strategy import HivetecStrategy
from rss2discord.providers.huggingface_trending.strategy import (
    HuggingFaceTrendingStrategy,
)
from rss2discord.providers.insomnia.prices import InsomniaPriceMonitor
from rss2discord.providers.insomnia.strategy import InsomniaStrategy
from rss2discord.providers.itmk_oglasnik.strategy import ITMkOglasnikStrategy
from rss2discord.providers.kariera_mk.strategy import KarieraMkStrategy
from rss2discord.providers.laptop_mk.prices import (
    ComputerMkPriceMonitor,
    LaptopMkPriceMonitor,
)
from rss2discord.providers.laptop_mk.strategy import LaptopMkStrategy
from rss2discord.providers.loging.prices import LogingPriceMonitor
from rss2discord.providers.loging.strategy import LogingStrategy
from rss2discord.providers.meteoalarm.strategy import MeteoAlarmStrategy
from rss2discord.providers.neksio.strategy import NeksioStrategy
from rss2discord.providers.neptun.prices import NeptunPriceMonitor
from rss2discord.providers.neptun.strategy import NeptunStrategy
from rss2discord.providers.openrouter_models.prices import OpenRouterPriceMonitor
from rss2discord.providers.openrouter_models.strategy import (
    OpenRouterModelsStrategy,
)
from rss2discord.providers.pazar3.catalog import Pazar3CatalogClient
from rss2discord.providers.pazar3.pacing import Pazar3RequestPacer
from rss2discord.providers.pazar3.prices import Pazar3PriceMonitor
from rss2discord.providers.pazar3.strategy import Pazar3Strategy
from rss2discord.providers.phones_mk.prices import PhonesMkPriceMonitor
from rss2discord.providers.phones_mk.strategy import PhonesMkStrategy
from rss2discord.providers.proxnet.prices import ProxnetPriceMonitor
from rss2discord.providers.proxnet.strategy import ProxnetStrategy
from rss2discord.providers.reddit.strategy import RedditStrategy
from rss2discord.providers.registry import (
    STRATEGY_SPECS,
    BackgroundPriceMonitor,
    SharedPriceMonitorDependencies,
    build_discovery_strategies,
    build_discovery_strategy,
    build_provider_price_monitor,
)
from rss2discord.providers.reklama5.strategy import Reklama5Strategy
from rss2discord.providers.riversoft.prices import RiverSoftPriceMonitor
from rss2discord.providers.riversoft.strategy import RiverSoftStrategy
from rss2discord.providers.setec.prices import SetecPriceMonitor
from rss2discord.providers.setec.strategy import SetecStrategy
from rss2discord.providers.shopify.strategy import ShopifyStrategy
from rss2discord.providers.show_hn.strategy import ShowHnStrategy
from rss2discord.providers.small_classifieds.strategy import SmallClassifiedsStrategy
from rss2discord.providers.statuspage.strategy import StatuspageStrategy
from rss2discord.providers.technomarket.prices import TechnomarketPriceMonitor
from rss2discord.providers.technomarket.strategy import TechnomarketStrategy
from rss2discord.providers.time_mk.strategy import TimeMkStrategy
from rss2discord.providers.tweets.strategy import TweetsStrategy
from rss2discord.providers.vrabotuvanje.strategy import VrabotuvanjeStrategy
from rss2discord.providers.wolfinet.prices import WolfinetPriceMonitor
from rss2discord.providers.wolfinet.strategy import WolfinetStrategy
from rss2discord.providers.woocommerce.prices import WooCommercePriceMonitor
from rss2discord.providers.woocommerce.strategy import WooCommerceStrategy
from rss2discord.retries import FetchRetryPolicy, SQLiteRetryPolicy
from rss2discord.runtime.prices import PriceJobDependencies, build_price_jobs
from rss2discord.transports import RSSStrategy, XenForoStrategy
from rss2discord.transports.price_monitor import PriceAlertDelivery
from tests.app_helpers import FakeSender
from tests.runtime_helpers import FakeClock

DEFAULT_PRICE_INTERVAL = 3_600
PRICE_INTERVAL_FOR: dict[str, int] = {"gjirafa50": 21_600}
EXPECTED_DISCOVERY_TYPES: dict[str, type[object]] = {
    "air_quality": AirQualityStrategy,
    "ananas": AnanasStrategy,
    "anhoch": AnhochStrategy,
    "cccenter": CCCenterStrategy,
    "ddstore": DDStoreStrategy,
    "cisa_kev": CisaKevStrategy,
    "kariera_mk": KarieraMkStrategy,
    "vrabotuvanje": VrabotuvanjeStrategy,
    "github_advisories": GitHubAdvisoriesStrategy,
    "github_trending": GitHubTrendingStrategy,
    "awesome_selfhosted": AwesomeSelfhostedStrategy,
    "huggingface_trending": HuggingFaceTrendingStrategy,
    "statuspage": StatuspageStrategy,
    "show_hn": ShowHnStrategy,
    "emsc": EmscStrategy,
    "fakulteti_mk": FakultetiMkStrategy,
    "gjirafa50": Gjirafa50Strategy,
    "hetzner_auction": HetznerAuctionStrategy,
    "hivetec": HivetecStrategy,
    "itmk_oglasnik": ITMkOglasnikStrategy,
    "meteoalarm": MeteoAlarmStrategy,
    "neksio": NeksioStrategy,
    "neptun": NeptunStrategy,
    "openrouter_models": OpenRouterModelsStrategy,
    "pazar3": Pazar3Strategy,
    "proxnet": ProxnetStrategy,
    "reddit": RedditStrategy,
    "arctic_shift": RedditStrategy,
    "arctic_shift_nsfw": RedditStrategy,
    "brightdata_reddit": RedditStrategy,
    "reklama5": Reklama5Strategy,
    "rss": RSSStrategy,
    "setec": SetecStrategy,
    "technomarket": TechnomarketStrategy,
    "ekupi": EkupiStrategy,
    "time_mk": TimeMkStrategy,
    "tweets": TweetsStrategy,
    "tweets_retweets": TweetsStrategy,
    "tweets_all": TweetsStrategy,
    "wolfinet": WolfinetStrategy,
    "laptop_mk": LaptopMkStrategy,
    "computer_mk": LaptopMkStrategy,
    "insomnia": InsomniaStrategy,
    "pazar5": SmallClassifiedsStrategy,
    "seprodava": SmallClassifiedsStrategy,
    "licitacija": SmallClassifiedsStrategy,
    "loging": LogingStrategy,
    "phones_mk": PhonesMkStrategy,
    "riversoft": RiverSoftStrategy,
    "shopify": ShopifyStrategy,
    "woocommerce": WooCommerceStrategy,
    "xenforo": XenForoStrategy,
}
EXPECTED_MONITOR_TYPES: dict[str, type[object]] = {
    "ananas": AnanasPriceMonitor,
    "anhoch": AnhochPriceMonitor,
    "cccenter": CCCenterPriceMonitor,
    "ddstore": DDStorePriceMonitor,
    "gjirafa50": Gjirafa50BackgroundPriceMonitor,
    "hetzner_cloud": HetznerCloudPriceMonitor,
    "hivetec": BackgroundPriceMonitor,
    "neksio": BackgroundPriceMonitor,
    "neptun": NeptunPriceMonitor,
    "openrouter_prices": OpenRouterPriceMonitor,
    "pazar3": Pazar3PriceMonitor,
    "proxnet": ProxnetPriceMonitor,
    "reklama5": BackgroundPriceMonitor,
    "setec": SetecPriceMonitor,
    "technomarket": TechnomarketPriceMonitor,
    "ekupi": EkupiPriceMonitor,
    "wolfinet": WolfinetPriceMonitor,
    "laptop_mk": LaptopMkPriceMonitor,
    "computer_mk": ComputerMkPriceMonitor,
    "insomnia": InsomniaPriceMonitor,
    "loging": LogingPriceMonitor,
    "phones_mk": PhonesMkPriceMonitor,
    "riversoft": RiverSoftPriceMonitor,
    "shopify": BackgroundPriceMonitor,
    "woocommerce": WooCommercePriceMonitor,
}


def make_feed(
    strategy: FeedStrategyName,
    *,
    feed_id: str | None = None,
    interval: float | None = None,
) -> FeedConfig:
    return FeedConfig(
        id=feed_id or f"{strategy}-feed",
        url="https://example.test/feed.xml",
        webhook="https://discord.test/webhooks/id/token",
        strategy=strategy,
        price_check_interval=interval,
    )


def make_shared_dependencies(
    store: DeliveryStore,
    clock: FakeClock,
) -> SharedPriceMonitorDependencies:
    return SharedPriceMonitorDependencies(
        snapshots=store,
        database_path=store.database_path,
        sender=FakeSender([]),
        fetch_retry_policy=FetchRetryPolicy(
            sleep=clock.sleep,
            on_retry=lambda error, delay: None,
        ),
        sqlite_retry_policy=SQLiteRetryPolicy(
            sleep=clock.sleep,
            on_retry=lambda error, delay: None,
        ),
        delivery=PriceAlertDelivery(clock.sleep, 0, lambda: False),
        pazar3_pacer=Pazar3RequestPacer(clock.monotonic),
    )


def test_strategy_labels_match_configuration_literal() -> None:
    assert set(STRATEGY_LABELS) == set(get_args(FeedStrategyName))


def test_strategy_specs_cover_configuration_and_metadata() -> None:
    assert set(STRATEGY_SPECS) == set(get_args(FeedStrategyName))
    assert set(STRATEGY_SPECS) == set(STRATEGY_METADATA)
    assert {
        name for name, spec in STRATEGY_SPECS.items() if spec.price_monitor is not None
    } == set(PRICE_STRATEGIES)


@pytest.mark.parametrize(
    ("strategy", "monitor_type"),
    [
        (strategy, monitor_type)
        for strategy, monitor_type in EXPECTED_MONITOR_TYPES.items()
        if hasattr(monitor_type, "label")
    ],
)
def test_price_monitor_labels_match_metadata(
    strategy: str,
    monitor_type: type[Any],
) -> None:
    assert monitor_type.label == STRATEGY_LABELS[strategy]


def test_price_only_strategies_have_no_discovery() -> None:
    assert STRATEGY_SPECS["hetzner_cloud"].discovery is None
    assert STRATEGY_SPECS["openrouter_prices"].discovery is None


def test_build_discovery_strategies_covers_every_strategy() -> None:
    clock = FakeClock(maximum_sleeps=1)
    pacer = Pazar3RequestPacer(clock.monotonic)

    strategies = build_discovery_strategies(
        is_shutdown_requested=lambda: False,
        sleep=clock.sleep,
        pazar3_pacer=pacer,
    )

    assert {name: type(strategy) for name, strategy in strategies.items()} == (
        EXPECTED_DISCOVERY_TYPES
    )
    pazar3 = strategies["pazar3"]
    assert isinstance(pazar3, Pazar3Strategy)
    assert pazar3._pacer is pacer


def test_build_discovery_strategy_builds_only_the_requested_provider() -> None:
    clock = FakeClock(maximum_sleeps=1)
    pacer = Pazar3RequestPacer(clock.monotonic)

    strategy = build_discovery_strategy(
        "pazar3",
        is_shutdown_requested=lambda: False,
        sleep=clock.sleep,
        pazar3_pacer=pacer,
    )

    assert isinstance(strategy, Pazar3Strategy)
    assert strategy._pacer is pacer
    assert (
        build_discovery_strategy(
            "openrouter_prices",
            is_shutdown_requested=lambda: False,
            sleep=clock.sleep,
            pazar3_pacer=pacer,
        )
        is None
    )
    assert (
        build_discovery_strategy(
            "not-a-strategy",
            is_shutdown_requested=lambda: False,
            sleep=clock.sleep,
            pazar3_pacer=pacer,
        )
        is None
    )


@pytest.mark.parametrize("strategy", get_args(FeedStrategyName))
def test_source_label_uses_registry_label(strategy: FeedStrategyName) -> None:
    assert source_label(make_feed(strategy)) == STRATEGY_LABELS[strategy]


@pytest.mark.parametrize("strategy", ["shopify", "woocommerce"])
def test_shop_platform_source_label_uses_the_configured_shop_name(
    strategy: FeedStrategyName,
) -> None:
    configured = make_feed(strategy).model_copy(update={"name": " All4net "})

    assert source_label(configured) == "All4net"


@pytest.mark.parametrize("strategy", sorted(PRICE_STRATEGIES))
def test_price_strategy_builds_monitor(
    strategy: FeedStrategyName,
    tmp_path: Path,
) -> None:
    interval = PRICE_INTERVAL_FOR.get(strategy, DEFAULT_PRICE_INTERVAL)
    feed = make_feed(strategy, interval=interval)
    clock = FakeClock(maximum_sleeps=1)

    with DeliveryStore(tmp_path / "state.db") as store:
        monitor = build_provider_price_monitor(
            feed,
            make_shared_dependencies(store, clock),
        )

    assert monitor is not None
    assert type(monitor) is EXPECTED_MONITOR_TYPES[strategy]


@pytest.mark.parametrize(
    "strategy",
    sorted(set(get_args(FeedStrategyName)) - PRICE_STRATEGIES),
)
def test_non_price_strategy_rejects_price_interval(
    strategy: FeedStrategyName,
) -> None:
    with pytest.raises(ValidationError):
        make_feed(strategy, interval=DEFAULT_PRICE_INTERVAL)


def test_gjirafa50_requires_long_price_interval() -> None:
    with pytest.raises(ValidationError):
        make_feed("gjirafa50", interval=DEFAULT_PRICE_INTERVAL)

    assert (
        make_feed(
            "gjirafa50",
            interval=PRICE_INTERVAL_FOR["gjirafa50"],
        ).price_check_interval
        == 21_600
    )


def test_build_price_jobs_preserves_feed_order(tmp_path: Path) -> None:
    clock = FakeClock(maximum_sleeps=1)
    config = AppConfig(
        feeds=(
            make_feed("anhoch", interval=3_600),
            make_feed("neksio", interval=5_400),
            make_feed("pazar3", interval=7_200),
            make_feed("anhoch", feed_id="anhoch-disabled", interval=None),
        ),
    )

    with DeliveryStore(tmp_path / "state.db") as store:
        jobs = build_price_jobs(
            config,
            PriceJobDependencies(
                store=store,
                sender=FakeSender([]),
                sleep=clock.sleep,
                delay_between_posts=0,
                is_shutdown_requested=lambda: False,
            ),
        )

    assert [job.name for job in jobs] == ["anhoch-feed", "neksio-feed", "pazar3-feed"]
    assert [job.interval for job in jobs] == [3_600, 5_400, 7_200]


def test_build_price_jobs_injects_shared_pazar3_pacer(tmp_path: Path) -> None:
    clock = FakeClock(maximum_sleeps=1)
    pacer = Pazar3RequestPacer(clock.monotonic)
    config = AppConfig(feeds=(make_feed("pazar3", interval=3_600),))

    with DeliveryStore(tmp_path / "state.db") as store:
        jobs = build_price_jobs(
            config,
            PriceJobDependencies(
                store=store,
                sender=FakeSender([]),
                sleep=clock.sleep,
                delay_between_posts=0,
                is_shutdown_requested=lambda: False,
                pazar3_pacer=pacer,
            ),
        )

    assert len(jobs) == 1
    run = jobs[0].run
    assert isinstance(run, partial)
    monitor = run.args[0]
    assert type(monitor) is Pazar3PriceMonitor
    assert isinstance(monitor._dependencies.catalog, Pazar3CatalogClient)
    assert monitor._dependencies.catalog._pacer is pacer


def test_build_price_jobs_propagates_shutdown_to_monitors(tmp_path: Path) -> None:
    clock = FakeClock(maximum_sleeps=1)
    config = AppConfig(
        feeds=(
            make_feed("anhoch", interval=3_600),
            make_feed("pazar3", interval=3_600),
        ),
    )

    with DeliveryStore(tmp_path / "state.db") as store:
        jobs = build_price_jobs(
            config,
            PriceJobDependencies(
                store=store,
                sender=FakeSender([]),
                sleep=clock.sleep,
                delay_between_posts=0,
                is_shutdown_requested=lambda: True,
            ),
        )

    assert len(jobs) == 2
    for job in jobs:
        run = job.run
        assert isinstance(run, partial)
        monitor = run.args[0]
        assert monitor._dependencies.delivery.is_shutdown_requested() is True
