from collections.abc import Mapping
from decimal import Decimal
from pathlib import Path
from typing import Annotated, ClassVar, Final, Literal, Self
from urllib.parse import quote

import yaml
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from rss2discord.defaults import DEFAULT_PRICE_INLINE_LIMIT
from rss2discord.provider_metadata import PRICE_STRATEGIES, RESTOCK_STRATEGIES
from rss2discord.url_normalization import (
    MAX_HTTP_URL_LENGTH,
    normalize_remote_media_url,
)

FeedIdValue = Annotated[
    str,
    Field(min_length=1, pattern=r"^[a-z0-9][a-z0-9._-]*$"),
]
NonEmptyString = Annotated[str, Field(min_length=1)]
WebhookName = Annotated[str, Field(min_length=1, max_length=80)]
FeedAdapterName = Literal["hackernews", "reddit"]
FeedStrategyName = Literal[
    "rss",
    "xenforo",
    "itmk_oglasnik",
    "ananas",
    "anhoch",
    "ddstore",
    "gjirafa50",
    "hivetec",
    "neksio",
    "neptun",
    "openrouter_models",
    "openrouter_prices",
    "pazar3",
    "laptop_mk",
    "computer_mk",
    "insomnia",
    "pazar5",
    "seprodava",
    "licitacija",
    "loging",
    "phones_mk",
    "proxnet",
    "reklama5",
    "riversoft",
    "reddit",
    "arctic_shift",
    "arctic_shift_nsfw",
    "brightdata_reddit",
    "setec",
    "shopify",
    "cccenter",
    "ekupi",
    "technomarket",
    "time_mk",
    "fakulteti_mk",
    "air_quality",
    "cisa_kev",
    "kariera_mk",
    "vrabotuvanje",
    "github_advisories",
    "github_trending",
    "awesome_selfhosted",
    "huggingface_trending",
    "statuspage",
    "show_hn",
    "emsc",
    "meteoalarm",
    "hetzner_auction",
    "hetzner_cloud",
    "tweets",
    "tweets_retweets",
    "tweets_all",
    "wolfinet",
    "woocommerce",
]
MIN_GJIRAFA50_PRICE_CHECK_INTERVAL: Final = 21_600
# Providers whose price snapshots report stock, so they can alert on restocks.
# Derived from StrategyMetadata.restock in provider_metadata.


class FeedConfig(BaseModel):
    model_config: ClassVar[ConfigDict] = ConfigDict(
        extra="forbid",
        frozen=True,
        hide_input_in_errors=True,
        str_strip_whitespace=True,
    )

    id: FeedIdValue
    url: NonEmptyString
    webhook: NonEmptyString
    name: str | None = None
    strategy: FeedStrategyName = "rss"
    seed_existing_on_first_fetch: bool = False
    adapter: FeedAdapterName | None = None
    hackernews_min_score: Annotated[int, Field(ge=1)] | None = None
    webhook_name: WebhookName | None = None
    webhook_avatar: str | None = None
    embed_color: Annotated[int, Field(ge=0, le=0xFFFFFF)] | None = None
    ordinary_check_interval: (
        Annotated[
            float,
            Field(ge=1, allow_inf_nan=False),
        ]
        | None
    ) = None
    price_check_interval: Annotated[float, Field(ge=1, allow_inf_nan=False)] | None = (
        None
    )
    price_inline_limit: Annotated[int, Field(ge=1, le=1000)] = (
        DEFAULT_PRICE_INLINE_LIMIT
    )
    price_min_change_percentage: Annotated[
        float,
        Field(ge=0, allow_inf_nan=False),
    ] = 0
    price_min_change_amount: Annotated[Decimal, Field(ge=0)] | None = None
    price_ignore_increases: bool = False
    restock_alerts: bool = False
    # Marks a shop's used goods, so the watchlist treats them like resold ones.
    resale: bool = False
    digest_threshold: Annotated[int, Field(ge=1)] | None = 100
    stale_after_days: Annotated[int, Field(ge=1)] | None = None
    # Overrides the global limit for a source that lists entries days late.
    max_post_age_days: Annotated[int, Field(ge=1)] | None = None

    @field_validator("webhook_avatar")
    @classmethod
    def require_safe_webhook_avatar(cls, value: str | None) -> str | None:
        if value is None:
            return None
        normalized = normalize_remote_media_url(value)
        if normalized is None:
            msg = "webhook_avatar must be a safe HTTPS URL"
            raise ValueError(msg)
        encoded = quote(normalized, safe=":/?#[]@!$&'*+,;=%-._~")
        if len(encoded) > MAX_HTTP_URL_LENGTH:
            msg = "webhook_avatar must not exceed 2048 encoded characters"
            raise ValueError(msg)
        return encoded

    @model_validator(mode="after")
    def validate_strategy_options(self) -> Self:
        self._validate_adapter_options()
        self._validate_price_interval()
        self._validate_price_options()
        self._validate_restock_alerts()
        return self

    def _validate_adapter_options(self) -> None:
        if (
            self.adapter is not None
            and self.strategy != "rss"
            and (self.adapter, self.strategy) != ("hackernews", "show_hn")
        ):
            msg = "feed adapters require the rss strategy"
            raise ValueError(msg)
        if self.hackernews_min_score is not None and self.adapter != "hackernews":
            msg = "hackernews_min_score requires the hackernews adapter"
            raise ValueError(msg)

    def _validate_price_interval(self) -> None:
        if self.price_check_interval is None:
            return
        if (
            self.strategy == "gjirafa50"
            and self.price_check_interval < MIN_GJIRAFA50_PRICE_CHECK_INTERVAL
        ):
            msg = "gjirafa50 price_check_interval must be at least 21600 seconds"
            raise ValueError(msg)
        if self.strategy not in PRICE_STRATEGIES:
            supported = ", ".join(sorted(PRICE_STRATEGIES))
            msg = f"price_check_interval requires a price strategy: {supported}"
            raise ValueError(msg)

    def _validate_price_options(self) -> None:
        if (
            self.price_inline_limit != DEFAULT_PRICE_INLINE_LIMIT
            and self.strategy not in PRICE_STRATEGIES
        ):
            supported = ", ".join(sorted(PRICE_STRATEGIES))
            msg = f"price_inline_limit requires a price strategy: {supported}"
            raise ValueError(msg)
        for field_name, enabled in (
            (
                "price_min_change_percentage",
                self.price_min_change_percentage != 0,
            ),
            ("price_min_change_amount", self.price_min_change_amount is not None),
            ("price_ignore_increases", self.price_ignore_increases),
        ):
            if enabled and self.strategy not in PRICE_STRATEGIES:
                supported = ", ".join(sorted(PRICE_STRATEGIES))
                msg = f"{field_name} requires a price strategy: {supported}"
                raise ValueError(msg)

    def _validate_restock_alerts(self) -> None:
        if self.restock_alerts and self.strategy not in RESTOCK_STRATEGIES:
            supported = ", ".join(sorted(RESTOCK_STRATEGIES))
            msg = f"restock_alerts requires a stock-aware price strategy: {supported}"
            raise ValueError(msg)


def _resolve_webhook_ref(
    section: dict[object, object],
    webhooks: Mapping[object, object],
    owner: str,
) -> dict[object, object]:
    if "webhook_ref" not in section:
        return section
    resolved = dict(section)
    ref = resolved.pop("webhook_ref")
    if "webhook" in resolved:
        msg = f"{owner} must set only one of webhook or webhook_ref"
        raise ValueError(msg)
    if not isinstance(ref, str) or not ref:
        msg = f"{owner} webhook_ref must be a non-empty string"
        raise ValueError(msg)
    webhook = webhooks.get(ref)
    if not isinstance(webhook, str) or not webhook:
        msg = f"unknown webhook_ref: {ref}"
        raise ValueError(msg)
    resolved["webhook"] = webhook
    return resolved


class DealsConfig(BaseModel):
    """Repost exceptional price drops from every price feed to one channel."""

    model_config: ClassVar[ConfigDict] = ConfigDict(
        extra="forbid",
        frozen=True,
        hide_input_in_errors=True,
        str_strip_whitespace=True,
    )

    webhook: NonEmptyString
    # How far below the product's usual price the new price must be.
    min_below_usual_percentage: Annotated[
        float,
        Field(gt=0, lt=100, allow_inf_nan=False),
    ] = 25
    # History needed before a product's usual price is trusted.
    min_tracked_days: Annotated[int, Field(ge=1)] = 30
    # Smallest saving per currency; a currency missing here never qualifies.
    min_savings: Mapping[
        Annotated[str, Field(min_length=1)],
        Annotated[Decimal, Field(ge=0)],
    ] = {"MKD": Decimal(1000), "EUR": Decimal(15)}
    exclude_feeds: tuple[FeedIdValue, ...] = ()

    @field_validator("min_savings")
    @classmethod
    def normalize_currencies(
        cls,
        value: Mapping[str, Decimal],
    ) -> dict[str, Decimal]:
        # Providers report upper-case codes, so ``mkd`` would never match.
        normalized: dict[str, Decimal] = {}
        for currency, amount in value.items():
            key = currency.strip().upper()
            if key in normalized:
                msg = f"duplicate min_savings currency: {key}"
                raise ValueError(msg)
            normalized[key] = amount
        return normalized


class WatchlistItem(BaseModel):
    """One wanted item, recognised by its name in a post."""

    model_config: ClassVar[ConfigDict] = ConfigDict(
        extra="forbid",
        frozen=True,
        hide_input_in_errors=True,
        str_strip_whitespace=True,
    )

    name: NonEmptyString
    # Text the title must contain, in any letter case; one of them is enough.
    match: NonEmptyString | Annotated[tuple[NonEmptyString, ...], Field(min_length=1)]
    # Also looks in the description, where sellers list a computer's parts.
    match_description: bool = False
    # Skips shops, except their `resale` feeds, for items that only matter
    # when resold.
    marketplaces_only: bool = False
    # Posts containing any of these in the searched text are skipped.
    exclude: tuple[NonEmptyString, ...] = ()
    # Keeps out accessories, which usually name the product they fit.
    min_price_mkd: Annotated[int, Field(ge=0)] = 0
    # Skips smaller price drops; new offers and restocks are always posted.
    min_price_drop_percentage: Annotated[
        float,
        Field(ge=0, lt=100, allow_inf_nan=False),
    ] = 0


class WatchlistConfig(BaseModel):
    """Repost offers of wanted items from every shop and marketplace feed."""

    model_config: ClassVar[ConfigDict] = ConfigDict(
        extra="forbid",
        frozen=True,
        hide_input_in_errors=True,
        str_strip_whitespace=True,
    )

    webhook: NonEmptyString
    # Discord user to ping with every post; quote it, since it is a long number.
    mention_user_id: Annotated[str, Field(pattern=r"^\d{17,20}$")] | None = None
    items: Annotated[tuple[WatchlistItem, ...], Field(min_length=1)]
    exclude_feeds: tuple[FeedIdValue, ...] = ()


LISTING_DEAL_STRATEGIES: Final = frozenset({"pazar3", "reklama5"})


class ListingDealsConfig(BaseModel):
    """Classify new marketplace listings with an LLM and spot underpriced ones."""

    model_config: ClassVar[ConfigDict] = ConfigDict(
        extra="forbid",
        frozen=True,
        hide_input_in_errors=True,
        str_strip_whitespace=True,
    )

    # Feeds to classify; empty means every Pazar3 and Reklama5 feed.
    feeds: tuple[FeedIdValue, ...] = ()
    # Post deals to the deals channel; otherwise only record and log them.
    post_deals: bool = False
    base_url: NonEmptyString = "https://opencode.ai/inference/go/openai/v1"
    model: NonEmptyString = "deepseek-v4.1-flash"
    # Environment variable holding the API key, so the key stays out of config.
    api_key_env: NonEmptyString = "OPENCODE_API_KEY"
    min_below_typical_percentage: Annotated[
        float,
        Field(gt=0, lt=100, allow_inf_nan=False),
    ] = 25
    # Far below the typical price usually means a scam, a typo, or a fake.
    max_below_typical_percentage: Annotated[
        float,
        Field(gt=0, lt=100, allow_inf_nan=False),
    ] = 60
    min_samples: Annotated[int, Field(ge=2)] = 5
    min_savings_mkd: Annotated[int, Field(ge=0)] = 1000

    @model_validator(mode="after")
    def require_ordered_bounds(self) -> Self:
        if self.max_below_typical_percentage <= self.min_below_typical_percentage:
            msg = (
                "listing_deals max_below_typical_percentage must exceed "
                "min_below_typical_percentage"
            )
            raise ValueError(msg)
        return self


class AppConfig(BaseModel):
    model_config: ClassVar[ConfigDict] = ConfigDict(
        extra="forbid",
        frozen=True,
        hide_input_in_errors=True,
    )

    refresh_interval: Annotated[float, Field(ge=1, allow_inf_nan=False)] = 300
    delay_between_feeds: Annotated[float, Field(ge=0, allow_inf_nan=False)] = 0
    host_delays: Mapping[
        str,
        Annotated[float, Field(ge=0, allow_inf_nan=False)],
    ] = {}
    webhooks: Mapping[NonEmptyString, NonEmptyString] = {}
    delay_between_posts: Annotated[float, Field(ge=0, allow_inf_nan=False)] = 2
    max_post_age_days: Annotated[int, Field(ge=0)] = 7
    state_retention_days: Annotated[int, Field(ge=0)] = 90
    state_backup_count: Annotated[int, Field(ge=0)] = 7
    log_file_count: Annotated[int, Field(ge=0)] = 5
    health_webhook: NonEmptyString | None = None
    health_summary_interval: Annotated[float, Field(ge=1, allow_inf_nan=False)] = 86_400
    deals: DealsConfig | None = None
    listing_deals: ListingDealsConfig | None = None
    watchlist: WatchlistConfig | None = None
    feeds: tuple[FeedConfig, ...] = ()

    @model_validator(mode="before")
    @classmethod
    def resolve_webhook_refs(cls, data: object) -> object:
        if not isinstance(data, dict):
            return data
        webhooks = data.get("webhooks")
        if not isinstance(webhooks, Mapping):
            webhooks = {}
        resolved_data = dict(data)
        for owner in ("deals", "watchlist"):
            section = data.get(owner)
            if isinstance(section, dict):
                resolved_data[owner] = _resolve_webhook_ref(section, webhooks, owner)
        feeds = data.get("feeds")
        if isinstance(feeds, (list, tuple)):
            resolved_data["feeds"] = tuple(
                _resolve_webhook_ref(feed, webhooks, "feed")
                if isinstance(feed, dict)
                else feed
                for feed in feeds
            )
        return resolved_data

    @model_validator(mode="after")
    def require_known_excluded_feeds(self) -> Self:
        feed_ids = {feed.id for feed in self.feeds}
        for owner, section in (("deals", self.deals), ("watchlist", self.watchlist)):
            if section is None:
                continue
            unknown = sorted(set(section.exclude_feeds) - feed_ids)
            if unknown:
                msg = f"{owner} exclude_feeds lists unknown feeds: {', '.join(unknown)}"
                raise ValueError(msg)
        return self

    @model_validator(mode="after")
    def require_valid_listing_deals(self) -> Self:
        listing_deals = self.listing_deals
        if listing_deals is None:
            return self
        if listing_deals.post_deals and self.deals is None:
            msg = "listing_deals post_deals requires the deals section"
            raise ValueError(msg)
        strategies = {feed.id: feed.strategy for feed in self.feeds}
        invalid = sorted(
            feed_id
            for feed_id in listing_deals.feeds
            if strategies.get(feed_id) not in LISTING_DEAL_STRATEGIES
        )
        if invalid:
            msg = (
                "listing_deals feeds must be Pazar3 or Reklama5 feeds: "
                f"{', '.join(invalid)}"
            )
            raise ValueError(msg)
        return self

    def listing_deal_feed_ids(self) -> frozenset[str]:
        """Return the feeds whose new listings are classified."""
        if self.listing_deals is None:
            return frozenset()
        if self.listing_deals.feeds:
            return frozenset(self.listing_deals.feeds)
        return frozenset(
            feed.id for feed in self.feeds if feed.strategy in LISTING_DEAL_STRATEGIES
        )

    @model_validator(mode="after")
    def require_unique_feed_ids(self) -> Self:
        feed_ids = [feed.id for feed in self.feeds]
        if len(feed_ids) != len(set(feed_ids)):
            msg = "feed IDs must be unique"
            raise ValueError(msg)
        return self

    @field_validator("host_delays")
    @classmethod
    def normalize_host_delays(
        cls,
        value: Mapping[str, float],
    ) -> dict[str, float]:
        normalized: dict[str, float] = {}
        for host, gap in value.items():
            key = host.strip().casefold()
            if not key:
                msg = "host_delays keys must be non-empty hostnames"
                raise ValueError(msg)
            if key in normalized:
                msg = f"duplicate host_delays key: {key}"
                raise ValueError(msg)
            normalized[key] = gap
        return normalized

    @model_validator(mode="after")
    def require_retention_covers_post_age(self) -> Self:
        if self.state_retention_days == 0:
            return self
        if self.max_post_age_days == 0 or (
            self.state_retention_days < self.max_post_age_days
        ):
            msg = (
                "state_retention_days must be 0 when max_post_age_days is 0, "
                "and otherwise at least max_post_age_days"
            )
            raise ValueError(msg)
        for feed in self.feeds:
            if (feed.max_post_age_days or 0) > self.state_retention_days:
                msg = (
                    f"feed {feed.id} max_post_age_days must not exceed "
                    "state_retention_days"
                )
                raise ValueError(msg)
        return self


def load_config(path: Path) -> AppConfig:
    with path.open(encoding="utf-8") as config_file:
        return AppConfig.model_validate(yaml.safe_load(config_file))
