from pathlib import Path

import pytest

from rss2discord.app import RSSToDiscord
from rss2discord.configuration import AppConfig, FeedConfig
from rss2discord.delivery_store import DeliveryStore
from rss2discord.fetch_errors import FeedFetchError
from rss2discord.models import SourceMetric
from rss2discord.providers.awesome_selfhosted.bounds import AWESOME_SELFHOSTED_URL
from rss2discord.providers.awesome_selfhosted.catalog import (
    AwesomeSelfhostedClient,
    parse_app_list,
)
from rss2discord.providers.awesome_selfhosted.strategy import AwesomeSelfhostedStrategy
from rss2discord.transports import paced_scan
from tests.app_helpers import FakeSender

KARAKEEP = (
    "- [Karakeep](https://karakeep.app/) - Bookmark app (with a touch of AI). "
    "([Demo](https://try.karakeep.app/signin), "
    "[Source Code](https://github.com/karakeep-app/karakeep)) "
    "`AGPL-3.0` `Nodejs/Docker`"
)
GHSTATS = (
    "- [ghstats](https://github.com/vladkens/ghstats) `⚠` - Your own GitHub "
    "analytics. `MIT` `Docker`"
)


def app_list(*entries: str) -> bytes:
    return "\n".join(
        [
            "# Awesome-Selfhosted",
            "## Table of contents",
            "- [Software](#software)",
            "## Software",
            "### Bookmarks and Link Sharing",
            "",
            "_Related: [Archiving](#archiving)_",
            "",
            *entries,
            "",
            "## List of Licenses",
            "- `MIT` - [MIT License](https://example.test/mit)",
        ],
    ).encode()


def test_apps_are_described_with_their_category_and_source() -> None:
    karakeep, ghstats = parse_app_list(app_list(KARAKEEP, GHSTATS))
    strategy = AwesomeSelfhostedStrategy()

    assert strategy.get_entry_id(karakeep) == "karakeep"
    data = strategy.get_entry_data(karakeep)
    assert data.title == "Karakeep"
    assert data.link == "https://karakeep.app/"
    assert data.description == "Bookmark app (with a touch of AI)."
    assert data.discussion_url == "https://github.com/karakeep-app/karakeep"
    assert data.discussion_label == "Source code"
    assert data.source_metrics == (
        SourceMetric("Category", "Bookmarks and Link Sharing"),
        SourceMetric("License", "AGPL-3.0"),
        SourceMetric("Platform", "Nodejs, Docker"),
    )

    data = strategy.get_entry_data(ghstats)
    assert data.description == "Your own GitHub analytics."
    assert data.discussion_url is None
    assert SourceMetric("Requires", "A proprietary service") in data.source_metrics


def test_an_app_added_after_the_first_scan_is_posted_once(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    pages = iter(
        [
            app_list(KARAKEEP),
            app_list(GHSTATS, KARAKEEP),
            app_list(GHSTATS, KARAKEEP),
        ],
    )
    monkeypatch.setattr(paced_scan.PacedScan, "fetch", lambda _scan, _url: next(pages))
    feed = FeedConfig(
        id="awesome-selfhosted",
        strategy="awesome_selfhosted",
        url=AWESOME_SELFHOSTED_URL,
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

    assert [message.entry.title for message in sender.messages] == ["ghstats"]


def test_a_malformed_entry_among_many_is_skipped(
    caplog: pytest.LogCaptureFixture,
) -> None:
    entries = [KARAKEEP.replace("[Karakeep]", f"[App {n}]") for n in range(10)]

    apps = parse_app_list(app_list(*entries, "- Broken entry"))

    assert len(apps) == 10
    assert "Skipped 1 malformed" in caplog.text


def test_an_app_listed_twice_is_kept_once() -> None:
    apps = parse_app_list(
        app_list(KARAKEEP, KARAKEEP.replace("Karakeep]", "karakeep]")),
    )

    assert [app.name for app in apps] == ["Karakeep"]


@pytest.mark.parametrize(
    "content",
    [
        b"",
        b"\xff",
        app_list(),
        app_list(KARAKEEP, "- Broken entry"),
        app_list(KARAKEEP).replace(b"## Software", b"## Apps"),
    ],
)
def test_an_unreadable_list_fails(content: bytes) -> None:
    with pytest.raises(FeedFetchError, match="InvalidResponse"):
        parse_app_list(content)


def test_only_the_official_list_is_accepted() -> None:
    with pytest.raises(FeedFetchError, match="InvalidUrl"):
        AwesomeSelfhostedClient().fetch_apps("https://example.test/README.md")
