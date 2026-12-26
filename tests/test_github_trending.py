from pathlib import Path

import pytest

from rss2discord.app import RSSToDiscord
from rss2discord.configuration import AppConfig, FeedConfig
from rss2discord.delivery_store import DeliveryStore
from rss2discord.fetch_errors import FeedFetchError
from rss2discord.models import SourceMetric
from rss2discord.providers.github_trending.catalog import parse_trending_url
from rss2discord.providers.github_trending.parser import parse_trending_page
from rss2discord.providers.github_trending.strategy import GitHubTrendingStrategy
from rss2discord.transports import paced_scan
from tests.app_helpers import FakeSender

URL = "https://github.com/trending"


def card(
    path: str = "/google/GNM",
    *,
    description: str = "<p class='col-9'>\n  Human models &amp; <b>perception</b>\n</p>",
    language: str = (
        '<span class="repo-language-color" style="background-color: #3572A5"></span>'
        '<span itemprop="programmingLanguage">Python</span>'
    ),
    gained: str = "1,826 stars today",
) -> str:
    return f"""
    <article class="Box-row">
      <a href="/sponsors/google">Sponsor</a>
      <h2 class="h3"><a href="{path}"><span>google /</span> GNM</a></h2>
      {description}
      <div>
        {language}
        <a href="{path}/stargazers"><svg></svg> 6,518</a>
        <a href="{path}/forks"><svg></svg> 565</a>
        <span class="d-inline-block float-sm-right"><svg></svg> {gained}</span>
      </div>
    </article>"""


def page(*cards: str) -> bytes:
    return f"<html><body><main>{''.join(cards)}</main></body></html>".encode()


def test_trending_repositories_post_with_the_top_ranked_last(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    content = page(card("/google/GNM"), card("/NVIDIA/garak"))
    monkeypatch.setattr(paced_scan.PacedScan, "fetch", lambda _scan, _url: content)
    strategy = GitHubTrendingStrategy()

    entries, title = strategy.fetch_entries(URL)

    assert title == "GitHub Trending"
    assert [strategy.get_entry_id(entry) for entry in entries] == [
        "nvidia/garak",
        "google/gnm",
    ]
    data = strategy.get_entry_data(entries[1])
    assert data.title == "google/GNM"
    assert data.link == "https://github.com/google/GNM"
    assert data.description == "Human models & perception"
    assert data.image_url == "https://github.com/google.png?size=128"
    assert data.accent_color == 0x3572A5
    assert data.timestamp is None
    assert data.source_metrics == (
        SourceMetric("Gained", "1,826 today"),
        SourceMetric("Stars", "6,518"),
        SourceMetric("Language", "Python"),
    )


def test_a_repository_listed_after_the_first_scan_is_posted_once(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    pages = iter(
        [
            page(card("/google/GNM")),
            page(card("/NVIDIA/garak"), card("/google/GNM")),
            page(card("/nvidia/garak")),
        ],
    )
    monkeypatch.setattr(paced_scan.PacedScan, "fetch", lambda _scan, _url: next(pages))
    feed = FeedConfig(
        id="github-trending",
        strategy="github_trending",
        url=URL,
        webhook="https://discord.example.test/hook",
    )
    sender = FakeSender([True])

    with DeliveryStore(tmp_path / "state.db") as store:
        app = RSSToDiscord(
            AppConfig(feeds=(feed,), delay_between_posts=0),
            store,
            sender,
        )
        app.process_feed(feed)
        assert sender.messages == []
        app.process_feed(feed)
        app.process_feed(feed)

    assert [message.entry.title for message in sender.messages] == ["NVIDIA/garak"]


def test_a_repository_may_have_no_description_or_language() -> None:
    [repository] = parse_trending_page(
        page(card(description="", language="", gained="1 star this week")),
    )

    assert repository.description == ""
    assert repository.language is None
    assert repository.language_color is None
    assert repository.gained == "1 this week"


def test_a_malformed_card_is_skipped(caplog: pytest.LogCaptureFixture) -> None:
    repositories = parse_trending_page(page(card("/login?x=/a/b"), card("/a/b.c")))

    assert [repository.full_name for repository in repositories] == ["a/b.c"]
    assert "Skipped 1 malformed" in caplog.text


def test_a_repository_listed_twice_is_kept_once() -> None:
    repositories = parse_trending_page(page(card("/a/b"), card("/A/B"), card("/a/c")))

    assert [repository.full_name for repository in repositories] == ["a/b", "a/c"]


def test_a_language_without_trending_repositories_is_empty() -> None:
    notice = (
        '<div class="blankslate"><h2>  It looks like we don\u2019t have any\n'
        "trending repositories for ABAP.</h2></div>"
    )

    assert parse_trending_page(notice.encode()) == ()


@pytest.mark.parametrize(
    "content",
    [page(), page(card("/broken")), page('<div class="blankslate">Oops</div>')],
)
def test_a_page_without_readable_cards_fails(content: bytes) -> None:
    with pytest.raises(FeedFetchError, match="InvalidPage"):
        parse_trending_page(content)


@pytest.mark.parametrize(
    "url",
    [
        URL,
        f"{URL}?since=weekly",
        f"{URL}/c%2B%2B?since=monthly&spoken_language_code=en",
    ],
)
def test_trending_urls_are_accepted(url: str) -> None:
    parse_trending_url(url)


@pytest.mark.parametrize(
    "url",
    [
        "http://github.com/trending",
        "https://user@github.com/trending",
        "https://github.com:8443/trending",
        "https://example.com/trending",
        "https://github.com/trending/developers",
        "https://github.com/trending/developers/python",
        "https://github.com/trending/developers%2Fpython",
        "https://github.com/trending/..",
        "https://github.com/trending/%2E%2E",
        "https://github.com/explore",
        f"{URL}#top",
        f"{URL}?since=yearly",
        f"{URL}?since",
        f"{URL}?since=yearly&since=daily",
        f"{URL}?spoken_language_code=english",
        f"{URL}?page=2",
        "https://[github.com/trending",
    ],
)
def test_other_urls_are_rejected(url: str) -> None:
    with pytest.raises(FeedFetchError, match="InvalidUrl"):
        parse_trending_url(url)


def test_repositories_below_the_minimum_stars_are_left_out(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fetched: list[str] = []
    content = page(
        card("/a/above", gained="1,826 stars today"),
        card("/a/equal", gained="100 stars today"),
        card("/a/below", gained="99 stars today"),
        card("/a/unreadable", gained="many"),
    )

    def fetch(_scan: object, url: str) -> bytes:
        fetched.append(url)
        return content

    monkeypatch.setattr(paced_scan.PacedScan, "fetch", fetch)

    entries, _ = GitHubTrendingStrategy().fetch_entries(
        f"{URL}/c%2B%2B?since=daily&min_stars=100",
    )

    assert [entry.name for entry in entries] == ["unreadable", "equal", "above"]
    assert fetched == [f"{URL}/c%2B%2B?since=daily"]


@pytest.mark.parametrize("minimum", ["", "0", "-5", "1.5", "many", "1000000"])
def test_an_invalid_minimum_is_rejected(minimum: str) -> None:
    with pytest.raises(FeedFetchError, match="InvalidUrl"):
        parse_trending_url(f"{URL}?min_stars={minimum}")
