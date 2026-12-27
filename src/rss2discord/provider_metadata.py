"""Canonical provider strategy metadata and display labels."""

from collections.abc import Mapping
from dataclasses import dataclass
from types import MappingProxyType
from typing import Final


@dataclass(frozen=True, slots=True)
class StrategyMetadata:
    """Display and capability metadata for one feed strategy."""

    label: str
    price: bool = False
    restock: bool = False


STRATEGY_METADATA: Final[Mapping[str, StrategyMetadata]] = MappingProxyType(
    {
        "air_quality": StrategyMetadata("Air Quality"),
        "ananas": StrategyMetadata("Ananas", price=True, restock=True),
        "anhoch": StrategyMetadata("Anhoch", price=True, restock=True),
        "arctic_shift": StrategyMetadata("Reddit"),
        "arctic_shift_nsfw": StrategyMetadata("Reddit"),
        "brightdata_reddit": StrategyMetadata("Reddit"),
        "cccenter": StrategyMetadata("CCCenter", price=True, restock=True),
        "ddstore": StrategyMetadata("DDStore", price=True, restock=True),
        "cisa_kev": StrategyMetadata("CISA KEV"),
        "kariera_mk": StrategyMetadata("Kariera.mk"),
        "vrabotuvanje": StrategyMetadata("Vrabotuvanje.com.mk"),
        "github_advisories": StrategyMetadata("GitHub Advisories"),
        "github_trending": StrategyMetadata("GitHub Trending"),
        "awesome_selfhosted": StrategyMetadata("Awesome-Selfhosted"),
        "huggingface_trending": StrategyMetadata("Hugging Face Trending"),
        "statuspage": StrategyMetadata("Statuspage"),
        "show_hn": StrategyMetadata("Show HN"),
        "emsc": StrategyMetadata("EMSC"),
        "fakulteti_mk": StrategyMetadata("Fakulteti.mk"),
        "gjirafa50": StrategyMetadata("Gjirafa50", price=True),
        "hetzner_auction": StrategyMetadata("Hetzner Auction"),
        "hetzner_cloud": StrategyMetadata(
            "Hetzner Cloud",
            price=True,
            restock=True,
        ),
        "hivetec": StrategyMetadata("Hivetec", price=True),
        "itmk_oglasnik": StrategyMetadata("IT.mk Oglasnik"),
        "meteoalarm": StrategyMetadata("MeteoAlarm"),
        "neksio": StrategyMetadata("Neksio", price=True),
        "ekupi": StrategyMetadata("eKupi", price=True),
        "neptun": StrategyMetadata("Neptun", price=True, restock=True),
        "openrouter_models": StrategyMetadata("OpenRouter"),
        "openrouter_prices": StrategyMetadata(
            "OpenRouter Prices",
            price=True,
        ),
        "pazar3": StrategyMetadata("Pazar3", price=True),
        "proxnet": StrategyMetadata("PROXNet", price=True),
        "reklama5": StrategyMetadata("Reklama5", price=True),
        "reddit": StrategyMetadata("Reddit"),
        "rss": StrategyMetadata("RSS"),
        "setec": StrategyMetadata("Setec", price=True),
        "technomarket": StrategyMetadata("Technomarket", price=True),
        "time_mk": StrategyMetadata("Time.mk"),
        "tweets": StrategyMetadata("Tweets"),
        "tweets_retweets": StrategyMetadata("Tweets"),
        "tweets_all": StrategyMetadata("Tweets"),
        "wolfinet": StrategyMetadata("Wolfinet", price=True),
        "laptop_mk": StrategyMetadata("Laptop.mk", price=True, restock=True),
        "computer_mk": StrategyMetadata("Computer.mk", price=True),
        "insomnia": StrategyMetadata("Insomnia", price=True),
        "pazar5": StrategyMetadata("Pazar5"),
        "seprodava": StrategyMetadata("SeProdava"),
        "licitacija": StrategyMetadata("Licitacija"),
        "loging": StrategyMetadata("Loging", price=True, restock=True),
        "phones_mk": StrategyMetadata("Phones.mk", price=True),
        "riversoft": StrategyMetadata("RiverSoft", price=True, restock=True),
        "shopify": StrategyMetadata("Shopify", price=True, restock=True),
        "woocommerce": StrategyMetadata("WooCommerce", price=True, restock=True),
        "xenforo": StrategyMetadata("Forum"),
    },
)
STRATEGY_LABELS: Final[Mapping[str, str]] = MappingProxyType(
    {name: metadata.label for name, metadata in STRATEGY_METADATA.items()},
)
PRICE_STRATEGIES: Final[frozenset[str]] = frozenset(
    name for name, metadata in STRATEGY_METADATA.items() if metadata.price
)
RESTOCK_STRATEGIES: Final[frozenset[str]] = frozenset(
    name for name, metadata in STRATEGY_METADATA.items() if metadata.restock
)
ADAPTER_LABELS: Final[dict[str, str]] = {
    "hackernews": "Hacker News",
    "reddit": "Reddit",
}
