import re
from pathlib import Path
from typing import get_args

import pytest
from pydantic import ValidationError

from rss2discord.configuration import (
    AppConfig,
    FeedConfig,
    FeedStrategyName,
    load_config,
)
from tests.configuration_helpers import write_config


def test_load_config_parses_valid_feed(tmp_path: Path) -> None:
    # Given
    config_path = tmp_path / "config.yaml"
    write_config(
        config_path,
        "  - id: news\n"
        "    name: News\n"
        "    url: https://example.test/feed.xml\n"
        "    webhook: https://discord.test/webhook\n"
        "    strategy: rss\n",
    )

    # When
    config = load_config(config_path)

    # Then
    assert config.refresh_interval == 60
    assert config.feeds[0].id == "news"
    assert config.feeds[0].strategy == "rss"
    assert not config.feeds[0].seed_existing_on_first_fetch


def test_load_config_defaults_price_inline_limit_to_100(tmp_path: Path) -> None:
    # Given
    config_path = tmp_path / "config.yaml"
    write_config(
        config_path,
        "  - id: news\n"
        "    url: https://example.test/feed.xml\n"
        "    webhook: https://discord.test/webhook\n",
    )

    # When
    config = load_config(config_path)

    # Then
    assert config.feeds[0].price_inline_limit == 100


@pytest.mark.parametrize("value", [1, 100, 1000])
def test_load_config_accepts_price_inline_limit_bounds(
    tmp_path: Path,
    value: int,
) -> None:
    # Given
    config_path = tmp_path / "config.yaml"
    write_config(
        config_path,
        "  - id: news\n"
        "    url: https://example.test/feed.xml\n"
        "    webhook: https://discord.test/webhook\n"
        "    strategy: anhoch\n"
        f"    price_inline_limit: {value}\n",
    )

    # When
    config = load_config(config_path)

    # Then
    assert config.feeds[0].price_inline_limit == value


@pytest.mark.parametrize("value", [0, 1001])
def test_load_config_rejects_invalid_price_inline_limit(
    tmp_path: Path,
    value: int,
) -> None:
    # Given
    config_path = tmp_path / "config.yaml"
    write_config(
        config_path,
        "  - id: news\n"
        "    url: https://example.test/feed.xml\n"
        "    webhook: https://discord.test/webhook\n"
        "    strategy: anhoch\n"
        f"    price_inline_limit: {value}\n",
    )

    # When / Then
    with pytest.raises(ValidationError):
        load_config(config_path)


def test_load_config_rejects_price_inline_limit_for_non_price_strategy(
    tmp_path: Path,
) -> None:
    # Given
    config_path = tmp_path / "config.yaml"
    write_config(
        config_path,
        "  - id: news\n"
        "    url: https://example.test/feed.xml\n"
        "    webhook: https://discord.test/webhook\n"
        "    price_inline_limit: 200\n",
    )

    # When / Then
    with pytest.raises(ValidationError, match="price_inline_limit requires"):
        load_config(config_path)


def test_load_config_parses_rss_first_fetch_baseline_opt_in(tmp_path: Path) -> None:
    # Given
    config_path = tmp_path / "config.yaml"
    write_config(
        config_path,
        "  - id: gitlab-main\n"
        "    url: https://gitlab.example.test/group/project/-/commits/main.atom\n"
        "    webhook: https://discord.test/webhook\n"
        "    seed_existing_on_first_fetch: true\n",
    )

    # When
    config = load_config(config_path)

    # Then
    assert config.feeds[0].seed_existing_on_first_fetch


def test_load_config_rejects_webhook_name_over_80_characters(
    tmp_path: Path,
) -> None:
    # Given
    config_path = tmp_path / "config.yaml"
    write_config(
        config_path,
        "  - id: news\n"
        "    url: https://example.test/feed.xml\n"
        "    webhook: https://discord.test/webhook\n"
        f"    webhook_name: {'n' * 81}\n",
    )

    # When / Then
    with pytest.raises(ValidationError):
        load_config(config_path)


@pytest.mark.parametrize(
    "webhook_avatar",
    [
        "http://example.test/avatar.png",
        "javascript:alert(1)",
        "https://user:secret@example.test/avatar.png",
        "https://example.test:bad/avatar.png",
        "https://localhost/avatar.png",
        "https://127.0.0.1/avatar.png",
        f"https://example.test/{'a' * 2_048}",
        f"https://example.test/{'é' * 400}",
    ],
)
def test_load_config_rejects_invalid_webhook_avatar_urls(
    tmp_path: Path,
    webhook_avatar: str,
) -> None:
    # Given
    config_path = tmp_path / "config.yaml"
    write_config(
        config_path,
        "  - id: news\n"
        "    url: https://example.test/feed.xml\n"
        "    webhook: https://discord.test/webhook\n"
        f"    webhook_avatar: {webhook_avatar}\n",
    )

    # When / Then
    with pytest.raises(ValidationError):
        load_config(config_path)


def test_load_config_preserves_valid_webhook_avatar_url(tmp_path: Path) -> None:
    # Given
    config_path = tmp_path / "config.yaml"
    write_config(
        config_path,
        "  - id: news\n"
        "    url: https://example.test/feed.xml\n"
        "    webhook: https://discord.test/webhook\n"
        "    webhook_avatar: https://cdn.example.test/avatar image.png?size=256\n",
    )

    # When
    config = load_config(config_path)

    # Then
    assert config.feeds[0].webhook_avatar == (
        "https://cdn.example.test/avatar%20image.png?size=256"
    )


def test_load_config_parses_delay_between_feeds(tmp_path: Path) -> None:
    # Given
    config_path = tmp_path / "config.yaml"
    config_path.write_text("delay_between_feeds: 61\nfeeds: []\n")

    # When
    config = load_config(config_path)

    # Then
    assert config.delay_between_feeds == 61


def test_load_config_rejects_negative_delay_between_feeds(tmp_path: Path) -> None:
    # Given
    config_path = tmp_path / "config.yaml"
    config_path.write_text("delay_between_feeds: -1\nfeeds: []\n")

    # When / Then
    with pytest.raises(ValidationError):
        load_config(config_path)


def test_load_config_normalizes_host_delays(tmp_path: Path) -> None:
    # Given
    config_path = tmp_path / "config.yaml"
    config_path.write_text(
        "host_delays:\n  Reklama5.COM: 5\n  www.pazar3.mk: 0\nfeeds: []\n",
    )

    # When
    config = load_config(config_path)

    # Then
    assert dict(config.host_delays) == {
        "reklama5.com": 5,
        "www.pazar3.mk": 0,
    }


def test_load_config_rejects_negative_host_delay(tmp_path: Path) -> None:
    # Given
    config_path = tmp_path / "config.yaml"
    config_path.write_text("host_delays:\n  example.test: -1\nfeeds: []\n")

    # When / Then
    with pytest.raises(ValidationError):
        load_config(config_path)


def test_load_config_rejects_empty_host_delay_key(tmp_path: Path) -> None:
    # Given
    config_path = tmp_path / "config.yaml"
    config_path.write_text('host_delays:\n  " ": 1\nfeeds: []\n')

    # When / Then
    with pytest.raises(ValidationError):
        load_config(config_path)


def test_load_config_resolves_webhook_refs(tmp_path: Path) -> None:
    # Given
    config_path = tmp_path / "config.yaml"
    config_path.write_text(
        "webhooks:\n"
        "  pazar3: https://discord.test/pazar3\n"
        "  reklama5: https://discord.test/reklama5\n"
        "feeds:\n"
        "  - id: pazar3-audio\n"
        "    url: https://example.test/pazar3\n"
        "    webhook_ref: pazar3\n"
        "  - id: reklama5-audio\n"
        "    url: https://example.test/reklama5\n"
        "    webhook_ref: reklama5\n",
    )

    # When
    config = load_config(config_path)

    # Then
    assert [feed.webhook for feed in config.feeds] == [
        "https://discord.test/pazar3",
        "https://discord.test/reklama5",
    ]


def test_load_config_rejects_unknown_webhook_ref(tmp_path: Path) -> None:
    # Given
    config_path = tmp_path / "config.yaml"
    config_path.write_text(
        "feeds:\n"
        "  - id: pazar3-audio\n"
        "    url: https://example.test/pazar3\n"
        "    webhook_ref: missing\n",
    )

    # When / Then
    with pytest.raises(ValidationError):
        load_config(config_path)


def test_load_config_rejects_mixed_webhook_sources(tmp_path: Path) -> None:
    # Given
    config_path = tmp_path / "config.yaml"
    config_path.write_text(
        "webhooks:\n"
        "  pazar3: https://discord.test/pazar3\n"
        "feeds:\n"
        "  - id: pazar3-audio\n"
        "    url: https://example.test/pazar3\n"
        "    webhook: https://discord.test/direct\n"
        "    webhook_ref: pazar3\n",
    )

    # When / Then
    with pytest.raises(ValidationError):
        load_config(config_path)


def test_load_config_rejects_missing_feed_id(tmp_path: Path) -> None:
    # Given
    config_path = tmp_path / "config.yaml"
    write_config(
        config_path,
        "  - url: https://example.test/feed.xml\n"
        "    webhook: https://discord.test/webhook\n",
    )

    # When / Then
    with pytest.raises(ValidationError):
        load_config(config_path)


def test_load_config_rejects_duplicate_feed_ids(tmp_path: Path) -> None:
    # Given
    config_path = tmp_path / "config.yaml"
    write_config(
        config_path,
        "  - id: news\n"
        "    url: https://example.test/one.xml\n"
        "    webhook: https://discord.test/one\n"
        "  - id: news\n"
        "    url: https://example.test/two.xml\n"
        "    webhook: https://discord.test/two\n",
    )

    # When / Then
    with pytest.raises(ValidationError):
        load_config(config_path)


def test_load_config_rejects_unknown_strategy(tmp_path: Path) -> None:
    # Given
    config_path = tmp_path / "config.yaml"
    write_config(
        config_path,
        "  - id: news\n"
        "    url: https://example.test/feed.xml\n"
        "    webhook: https://discord.test/webhook\n"
        "    strategy: typo\n",
    )

    # When / Then
    with pytest.raises(ValidationError):
        load_config(config_path)


def test_load_config_parses_hackernews_adapter(tmp_path: Path) -> None:
    # Given
    config_path = tmp_path / "config.yaml"
    write_config(
        config_path,
        "  - id: hacker-news\n"
        "    url: https://news.ycombinator.com/rss\n"
        "    webhook: https://discord.test/webhook\n"
        "    adapter: hackernews\n",
    )

    # When
    config = load_config(config_path)

    # Then
    assert config.feeds[0].adapter == "hackernews"


def test_load_config_parses_hackernews_min_score(tmp_path: Path) -> None:
    # Given
    config_path = tmp_path / "config.yaml"
    write_config(
        config_path,
        "  - id: hacker-news\n"
        "    url: https://news.ycombinator.com/rss\n"
        "    webhook: https://discord.test/webhook\n"
        "    adapter: hackernews\n"
        "    hackernews_min_score: 500\n",
    )

    # When
    config = load_config(config_path)

    # Then
    assert config.feeds[0].hackernews_min_score == 500


def test_load_config_rejects_hackernews_min_score_without_adapter(
    tmp_path: Path,
) -> None:
    # Given
    config_path = tmp_path / "config.yaml"
    write_config(
        config_path,
        "  - id: news\n"
        "    url: https://example.test/feed.xml\n"
        "    webhook: https://discord.test/webhook\n"
        "    hackernews_min_score: 500\n",
    )

    # When / Then
    with pytest.raises(
        ValidationError,
        match="hackernews_min_score requires",
    ):
        load_config(config_path)


def test_load_config_rejects_non_positive_hackernews_min_score(
    tmp_path: Path,
) -> None:
    # Given
    config_path = tmp_path / "config.yaml"
    write_config(
        config_path,
        "  - id: hacker-news\n"
        "    url: https://news.ycombinator.com/rss\n"
        "    webhook: https://discord.test/webhook\n"
        "    adapter: hackernews\n"
        "    hackernews_min_score: 0\n",
    )

    # When / Then
    with pytest.raises(ValidationError):
        load_config(config_path)


def test_load_config_rejects_unknown_adapter(tmp_path: Path) -> None:
    # Given
    config_path = tmp_path / "config.yaml"
    write_config(
        config_path,
        "  - id: news\n"
        "    url: https://example.test/feed.xml\n"
        "    webhook: https://discord.test/webhook\n"
        "    adapter: typo\n",
    )

    # When / Then
    with pytest.raises(ValidationError):
        load_config(config_path)


def test_load_config_rejects_adapter_with_xenforo_strategy(tmp_path: Path) -> None:
    # Given
    config_path = tmp_path / "config.yaml"
    write_config(
        config_path,
        "  - id: forum\n"
        "    url: https://forum.example.test/threads/topic.1/\n"
        "    webhook: https://discord.test/webhook\n"
        "    strategy: xenforo\n"
        "    adapter: reddit\n",
    )

    # When / Then
    with pytest.raises(ValidationError):
        load_config(config_path)


def test_load_config_parses_itmk_oglasnik_strategy(tmp_path: Path) -> None:
    # Given
    config_path = tmp_path / "config.yaml"
    write_config(
        config_path,
        "  - id: itmk-oglasnik\n"
        "    url: https://forum.it.mk/oglasnik/\n"
        "    webhook: https://discord.test/webhook\n"
        "    strategy: itmk_oglasnik\n",
    )

    # When
    config = load_config(config_path)

    # Then
    assert config.feeds[0].strategy == "itmk_oglasnik"


def test_load_config_rejects_adapter_with_itmk_oglasnik_strategy(
    tmp_path: Path,
) -> None:
    # Given
    config_path = tmp_path / "config.yaml"
    write_config(
        config_path,
        "  - id: itmk-oglasnik\n"
        "    url: https://forum.it.mk/oglasnik/\n"
        "    webhook: https://discord.test/webhook\n"
        "    strategy: itmk_oglasnik\n"
        "    adapter: reddit\n",
    )

    # When / Then
    with pytest.raises(ValidationError):
        load_config(config_path)


def test_load_config_parses_anhoch_strategy(tmp_path: Path) -> None:
    # Given
    config_path = tmp_path / "config.yaml"
    write_config(
        config_path,
        "  - id: anhoch-new-products\n"
        "    url: https://www.anhoch.com/products?inStockOnly=2\n"
        "    webhook: https://discord.test/webhook\n"
        "    strategy: anhoch\n",
    )

    # When
    config = load_config(config_path)

    # Then
    assert config.feeds[0].strategy == "anhoch"


def test_load_config_parses_gjirafa50_strategy_with_price_monitor(
    tmp_path: Path,
) -> None:
    # Given
    config_path = tmp_path / "config.yaml"
    write_config(
        config_path,
        "  - id: gjirafa50-products\n"
        "    url: https://gjirafa50.mk/\n"
        "    webhook: https://discord.test/webhook\n"
        "    strategy: gjirafa50\n"
        "    price_check_interval: 21600\n",
    )

    # When
    config = load_config(config_path)

    # Then
    assert config.feeds[0].strategy == "gjirafa50"
    assert config.feeds[0].price_check_interval == 21600


def test_load_config_parses_ananas_strategy_with_price_monitor(
    tmp_path: Path,
) -> None:
    # Given
    config_path = tmp_path / "config.yaml"
    write_config(
        config_path,
        "  - id: ananas-computers\n"
        "    url: https://ananas.mk/kategorii/it-shop/kompjuteri-i-kompjuterska-oprema\n"
        "    webhook: https://discord.test/webhook\n"
        "    strategy: ananas\n"
        "    price_check_interval: 3600\n",
    )

    # When
    config = load_config(config_path)

    # Then
    assert config.feeds[0].strategy == "ananas"
    assert config.feeds[0].price_check_interval == 3600


def test_config_example_lists_every_strategy() -> None:
    config_path = Path(__file__).resolve().parents[1] / "config" / "config.example.yaml"
    text = config_path.read_text(encoding="utf-8")
    line = next(
        (line for line in text.splitlines() if 'strategy: "rss" # Optional:' in line),
        None,
    )
    assert line is not None, "config example strategy line not found"

    assert set(re.findall(r"'([a-z0-9_]+)'", line)) == set(
        get_args(FeedStrategyName),
    )


def test_state_retention_days_defaults_and_rejects_negative() -> None:
    assert AppConfig().state_retention_days == 90

    with pytest.raises(ValidationError):
        AppConfig(state_retention_days=-1)


def test_intervals_require_at_least_one_second() -> None:
    with pytest.raises(ValidationError):
        AppConfig(refresh_interval=0.5)
    with pytest.raises(ValidationError):
        AppConfig(health_summary_interval=0.5)
    with pytest.raises(ValidationError):
        FeedConfig(
            id="feed",
            url="https://example.test/feed.xml",
            webhook="https://discord.test/webhook",
            ordinary_check_interval=0.5,
        )
    with pytest.raises(ValidationError):
        FeedConfig(
            id="feed",
            url="https://example.test/feed.xml",
            webhook="https://discord.test/webhook",
            strategy="ananas",
            price_check_interval=0.5,
        )


def test_retention_must_cover_max_post_age() -> None:
    AppConfig(max_post_age_days=0, state_retention_days=0)
    AppConfig(max_post_age_days=7, state_retention_days=7)
    with pytest.raises(ValidationError):
        AppConfig(max_post_age_days=0, state_retention_days=1)
    with pytest.raises(ValidationError):
        AppConfig(max_post_age_days=7, state_retention_days=6)


def test_retention_must_cover_a_feeds_own_max_post_age() -> None:
    feed = FeedConfig(
        id="late",
        url="https://example.test/feed.xml",
        webhook="https://discord.test/webhook",
        max_post_age_days=30,
    )
    AppConfig(feeds=(feed,), max_post_age_days=1, state_retention_days=30)
    AppConfig(feeds=(feed,), max_post_age_days=1, state_retention_days=0)
    with pytest.raises(ValidationError, match="feed late max_post_age_days"):
        AppConfig(feeds=(feed,), max_post_age_days=1, state_retention_days=29)


def test_health_summary_config_defaults_and_validation() -> None:
    config = AppConfig()
    assert config.health_webhook is None
    assert config.health_summary_interval == 86_400

    with pytest.raises(ValidationError):
        AppConfig(health_summary_interval=0)
    with pytest.raises(ValidationError):
        AppConfig(health_webhook="")
