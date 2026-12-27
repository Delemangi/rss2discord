"""Generic tweets strategy tests."""

from datetime import UTC, datetime, timedelta
from io import BytesIO
from urllib.parse import urlsplit

import feedparser
import pytest
import requests

from rss2discord.fetch_errors import FeedFetchError
from rss2discord.providers.tweets.strategy import (
    MAX_NITTER_INSTANCE_COOLDOWN_SECONDS,
    NITTER_INSTANCE_COOLDOWN_SECONDS,
    TWEET_TITLE_LIMIT,
    TWEETS_FALLBACK_LABEL,
    TWEETS_MEDIA_TITLE,
    NitterInstancePreference,
    TweetsStrategy,
    _candidate_urls,
    _x_status_link,
)
from rss2discord.retries import FeedFetchInterruptedError

FEED = """<?xml version="1.0" encoding="UTF-8"?>
<rss version="2.0">
  <channel>
    <title>OpenCode / @opencode</title>
    <item>
      <title>Original tweet</title>
      <link>https://nitter.kareem.one/opencode/status/111#m</link>
      <guid>111</guid>
      <pubDate>Wed, 18 Nov 2026 17:28:40 GMT</pubDate>
      <description><![CDATA[Hello <img src="https://pbs.twimg.com/media/x.jpg" />]]></description>
    </item>
    <item>
      <title>R to @opencode: reply</title>
      <link>https://nitter.kareem.one/opencode/status/222#m</link>
      <guid>222</guid>
      <pubDate>Wed, 18 Nov 2026 17:28:41 GMT</pubDate>
      <description>Reply</description>
    </item>
    <item>
      <title>RT by @opencode: retweet</title>
      <link>https://nitter.kareem.one/opencode/status/333#m</link>
      <guid>333</guid>
      <pubDate>Wed, 18 Nov 2026 17:28:42 GMT</pubDate>
      <description>Retweet</description>
    </item>
    <item>
      <title>Pinned: pinned tweet</title>
      <link>https://nitter.kareem.one/opencode/status/444#m</link>
      <guid>444</guid>
      <pubDate>Wed, 18 Nov 2026 17:28:43 GMT</pubDate>
      <description>Pinned</description>
    </item>
    <item>
      <title>R to the moon</title>
      <link>https://nitter.kareem.one/opencode/status/555#m</link>
      <guid>555</guid>
      <pubDate>Wed, 18 Nov 2026 17:28:44 GMT</pubDate>
      <description>Not a reply</description>
    </item>
    <item>
      <title>RT by the way</title>
      <link>https://nitter.kareem.one/opencode/status/666#m</link>
      <guid>666</guid>
      <pubDate>Wed, 18 Nov 2026 17:28:45 GMT</pubDate>
      <description>Not a retweet</description>
    </item>
    <item>
      <title>Another account tweet</title>
      <link>https://nitter.example/other/status/777#m</link>
      <guid>777</guid>
      <pubDate>Wed, 18 Nov 2026 17:28:46 GMT</pubDate>
      <description>Other</description>
    </item>
    <item>
      <title>No handle in link</title>
      <link>https://nitter.example/i/web/status/888</link>
      <guid>888</guid>
      <pubDate>Wed, 18 Nov 2026 17:28:47 GMT</pubDate>
      <description>Unusual link</description>
    </item>
  </channel>
</rss>
"""


def _strategy(
    monkeypatch: pytest.MonkeyPatch,
    *,
    title: str = "OpenCode / @opencode",
) -> TweetsStrategy:
    entries = feedparser.parse(FEED).entries
    strategy = TweetsStrategy()
    monkeypatch.setattr(
        strategy._rss,
        "fetch_entries",
        lambda _url: (entries, title),
    )
    return strategy


def test_tweets_keeps_only_original_tweets(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Given
    strategy = _strategy(monkeypatch)

    # When
    filtered, title = strategy.fetch_entries("https://nitter.kareem.one/opencode/rss")

    # Then
    assert title == "OpenCode / @opencode"
    assert [strategy.get_entry_id(entry) for entry in filtered] == [
        "111",
        "555",
        "666",
        "777",
        "888",
    ]
    assert strategy.seed_existing_on_first_fetch is True


def test_tweets_can_include_retweets(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Given
    entries = feedparser.parse(FEED).entries
    strategy = TweetsStrategy(include_retweets=True)
    monkeypatch.setattr(
        strategy._rss,
        "fetch_entries",
        lambda _url: (entries, "OpenCode / @opencode"),
    )

    # When
    filtered, _title = strategy.fetch_entries("https://nitter.kareem.one/opencode/rss")

    # Then
    assert [strategy.get_entry_id(entry) for entry in filtered] == [
        "111",
        "333",
        "555",
        "666",
        "777",
        "888",
    ]


def test_tweets_link_to_x_and_keep_the_nitter_link(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Given
    strategy = _strategy(monkeypatch)
    filtered, _title = strategy.fetch_entries(
        "https://nitter.kareem.one/opencode/rss",
    )

    # When / Then
    first = strategy.get_entry_data(filtered[0])
    assert first.link == "https://x.com/opencode/status/111"
    assert first.discussion_url == "https://nitter.kareem.one/opencode/status/111"
    assert first.discussion_label == "Nitter"
    assert first.image_url == "https://pbs.twimg.com/media/x.jpg"
    assert first.image_urls == ("https://pbs.twimg.com/media/x.jpg",)
    assert strategy.get_entry_data(filtered[2]).link == (
        "https://x.com/opencode/status/666"
    )
    assert strategy.get_entry_data(filtered[3]).link == (
        "https://x.com/other/status/777"
    )
    web = strategy.get_entry_data(filtered[4])
    assert web.link == "https://x.com/i/web/status/888"
    assert web.discussion_url == "https://nitter.example/i/web/status/888"


@pytest.mark.parametrize(
    "link",
    [
        "https://nitter.example/opencode",
        "https://nitter.example/opencode/status/abc",
        "https://nitter.example/not-a-handle!/status/1",
        "https://nitter.example/opencode/status/1/photo/1",
    ],
)
def test_tweets_keep_the_nitter_link_when_it_is_no_status(link: str) -> None:
    # Given
    entry = feedparser.parse(FEED).entries[0]
    entry["link"] = link

    # When
    data = TweetsStrategy().get_entry_data(entry)

    # Then
    assert data.discussion_url is None
    assert data.discussion_label is None


def test_tweets_head_a_long_tweet_with_its_first_line() -> None:
    # Given a multi-line tweet too long for one heading
    entry = feedparser.parse(FEED).entries[0]
    lines = [
        "i underestimated how controversial making a programming language would be",
        "there's still a lot of sensitivity and pride related to this",
        (
            "our only goal with it is to have fun. you don't have to use it. "
            "whatever you're using is better. you are smarter and hotter"
        ),
    ]
    entry["title"] = " ".join(lines)
    entry["summary"] = "<p>" + "<br><br>".join(lines) + "</p>"

    # When
    data = TweetsStrategy().get_entry_data(entry)

    # Then the heading is the first line and the body is only what follows
    assert data.title == lines[0]
    assert data.description == "\n\n".join(lines[1:])


def test_tweets_head_a_long_one_line_tweet_with_its_first_sentence() -> None:
    # Given
    entry = feedparser.parse(FEED).entries[0]
    first = "OpenCode Console now supports keyless auth for every model."
    rest = "Calling models from CI " + "or anywhere that supports OIDC " * 6
    entry["title"] = f"{first} {rest.strip()}"
    entry["summary"] = f"<p>{first} {rest.strip()}</p>"

    # When
    data = TweetsStrategy().get_entry_data(entry)

    # Then
    assert data.title == first
    assert data.description == rest.strip()


def test_tweets_label_a_repost_instead_of_prefixing_its_heading() -> None:
    # Given
    entry = feedparser.parse(FEED).entries[0]
    first = "going through a crisis and this pic made me feel better"
    rest = "ILY twilight " * 20
    entry["title"] = f"RT by @stelasync: {first} {rest.strip()}"
    entry["summary"] = f"<p>{first}<br>{rest.strip()}</p>"

    # When
    data = TweetsStrategy(include_retweets=True).get_entry_data(entry)

    # Then
    assert data.title == first
    assert data.categories == ("Reposted",)
    assert data.description == rest.strip()


def test_tweets_upgrades_nitter_image_urls(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Given
    entries = feedparser.parse(FEED).entries
    entries[0]["summary"] = (
        '<p>Photo</p><img src="http://nitter.kareem.one/pic/media%2Fabc.jpg" />'
    )
    strategy = TweetsStrategy()
    monkeypatch.setattr(
        strategy._rss,
        "fetch_entries",
        lambda _url: (entries, "OpenCode / @opencode"),
    )

    # When
    filtered, _title = strategy.fetch_entries(
        "https://nitter.kareem.one/opencode/rss",
    )

    # Then
    assert strategy.get_entry_data(filtered[0]).image_url == (
        "https://pbs.twimg.com/media/abc.jpg"
    )
    assert strategy.get_entry_data(filtered[0]).image_urls == (
        "https://pbs.twimg.com/media/abc.jpg",
    )


def test_tweets_prefers_attached_media_over_link_cards(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Given
    entries = feedparser.parse(FEED).entries
    entries[0]["summary"] = (
        '<img src="http://nitter.kareem.one/pic/card_img%2F1%2Fcard.jpg" />'
        '<img src="http://nitter.kareem.one/pic/media%2Fphoto.jpg" />'
    )
    strategy = TweetsStrategy()
    monkeypatch.setattr(
        strategy._rss,
        "fetch_entries",
        lambda _url: (entries, "OpenCode / @opencode"),
    )

    # When
    filtered, _title = strategy.fetch_entries(
        "https://nitter.kareem.one/opencode/rss",
    )

    # Then
    assert strategy.get_entry_data(filtered[0]).image_url == (
        "https://pbs.twimg.com/media/photo.jpg"
    )
    assert strategy.get_entry_data(filtered[0]).image_urls == (
        "https://pbs.twimg.com/media/photo.jpg",
    )


def test_tweets_exposes_every_attached_image(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Given
    entries = feedparser.parse(FEED).entries
    entries[0]["summary"] = (
        '<img src="http://nitter.kareem.one/pic/media%2Ffirst.jpg" />'
        '<img src="http://nitter.kareem.one/pic/media%2Fsecond.jpg" />'
    )
    strategy = TweetsStrategy()
    monkeypatch.setattr(
        strategy._rss,
        "fetch_entries",
        lambda _url: (entries, "OpenCode / @opencode"),
    )

    # When
    filtered, _title = strategy.fetch_entries(
        "https://nitter.kareem.one/opencode/rss",
    )

    # Then
    data = strategy.get_entry_data(filtered[0])
    assert data.image_url == "https://pbs.twimg.com/media/first.jpg"
    assert data.image_urls == (
        "https://pbs.twimg.com/media/first.jpg",
        "https://pbs.twimg.com/media/second.jpg",
    )


def test_tweets_drops_description_that_repeats_the_title(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Given
    entries = feedparser.parse(FEED).entries
    entries[0]["title"] = "Identical text"
    entries[0]["summary"] = "<p>Identical text</p>"
    strategy = TweetsStrategy()
    monkeypatch.setattr(
        strategy._rss,
        "fetch_entries",
        lambda _url: (entries, "OpenCode / @opencode"),
    )

    # When
    filtered, _title = strategy.fetch_entries(
        "https://nitter.kareem.one/opencode/rss",
    )

    # Then
    data = strategy.get_entry_data(filtered[0])
    assert data.title == "Identical text"
    assert data.description == ""


def test_tweets_clips_long_title_and_continues_it_in_the_body(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Given
    long_text = " ".join(["word"] * 40)
    entries = feedparser.parse(FEED).entries
    entries[0]["title"] = long_text
    entries[0]["summary"] = f"<p>{long_text}</p>"
    strategy = TweetsStrategy()
    monkeypatch.setattr(
        strategy._rss,
        "fetch_entries",
        lambda _url: (entries, "OpenCode / @opencode"),
    )

    # When
    filtered, _title = strategy.fetch_entries(
        "https://nitter.kareem.one/opencode/rss",
    )

    # Then
    data = strategy.get_entry_data(filtered[0])
    assert data.title.endswith("…")
    assert len(data.title) <= TWEET_TITLE_LIMIT
    shown = len(data.title.removesuffix("…").split())
    assert data.description == "…" + " ".join(["word"] * (40 - shown))


def test_tweets_can_include_everything(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Given
    entries = feedparser.parse(FEED).entries
    strategy = TweetsStrategy(
        include_retweets=True,
        include_replies=True,
        include_pinned=True,
    )
    monkeypatch.setattr(
        strategy._rss,
        "fetch_entries",
        lambda _url: (entries, "OpenCode / @opencode"),
    )

    # When
    filtered, _title = strategy.fetch_entries("https://nitter.kareem.one/opencode/rss")

    # Then
    assert [strategy.get_entry_id(entry) for entry in filtered] == [
        "111",
        "222",
        "333",
        "444",
        "555",
        "666",
        "777",
        "888",
    ]


def test_tweets_does_not_repeat_reply_text(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Given
    entries = feedparser.parse(FEED).entries
    entries[0]["title"] = "R to @opencode: Same text"
    entries[0]["summary"] = "<p>Same text</p>"
    strategy = TweetsStrategy(
        include_retweets=True,
        include_replies=True,
        include_pinned=True,
    )
    monkeypatch.setattr(
        strategy._rss,
        "fetch_entries",
        lambda _url: (entries, "OpenCode / @opencode"),
    )

    # When
    filtered, _title = strategy.fetch_entries(
        "https://nitter.kareem.one/opencode/rss",
    )

    # Then
    data = strategy.get_entry_data(filtered[0])
    assert data.title == "R to @opencode: Same text"
    assert data.description == ""


def test_tweets_does_not_repeat_pinned_text(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Given
    entries = feedparser.parse(FEED).entries
    entries[0]["title"] = "Pinned: Same text"
    entries[0]["summary"] = "<p>Same text</p>"
    strategy = TweetsStrategy(
        include_retweets=True,
        include_replies=True,
        include_pinned=True,
    )
    monkeypatch.setattr(
        strategy._rss,
        "fetch_entries",
        lambda _url: (entries, "OpenCode / @opencode"),
    )

    # When
    filtered, _title = strategy.fetch_entries(
        "https://nitter.kareem.one/opencode/rss",
    )

    # Then
    data = strategy.get_entry_data(filtered[0])
    assert data.title == "Pinned: Same text"
    assert data.description == ""


def test_tweets_do_not_repeat_text_whose_link_is_shortened() -> None:
    entry = feedparser.FeedParserDict(
        title="RT by @stelasync: Look https://x.com/i/web/status/2136671166576345530",
        link="https://nitter.netbub.com/someone/status/1#m",
        id="1",
        summary="<p>Look nitter.netbub.com/i/web/status/213667116…</p>",
    )

    data = TweetsStrategy(include_retweets=True).get_entry_data(entry)

    assert data.title == "Look https://x.com/i/web/status/2136671166576345530"
    assert data.description == ""


def test_tweets_does_not_repeat_retweet_text(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Given
    entries = feedparser.parse(FEED).entries
    entries[0]["title"] = "RT by @opencode: Same text"
    entries[0]["summary"] = "<p>Same text</p>"
    strategy = TweetsStrategy(include_retweets=True)
    monkeypatch.setattr(
        strategy._rss,
        "fetch_entries",
        lambda _url: (entries, "OpenCode / @opencode"),
    )

    # When
    filtered, _title = strategy.fetch_entries(
        "https://nitter.kareem.one/opencode/rss",
    )

    # Then
    data = strategy.get_entry_data(filtered[0])
    assert data.title == "Same text"
    assert data.description == ""


def test_tweets_does_not_repeat_old_style_retweet_text(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Given
    entries = feedparser.parse(FEED).entries
    entries[0]["title"] = "RT @other: Same text"
    entries[0]["summary"] = "<p>RT @other: Same text</p>"
    entries[0]["link"] = "https://nitter.kareem.one/other/status/111#m"
    strategy = TweetsStrategy(include_retweets=True)
    monkeypatch.setattr(
        strategy._rss,
        "fetch_entries",
        lambda _url: (entries, "OpenCode / @opencode"),
    )

    # When
    filtered, _title = strategy.fetch_entries(
        "https://nitter.kareem.one/opencode/rss",
    )

    # Then
    data = strategy.get_entry_data(filtered[0])
    assert data.title == "Same text"
    assert data.categories == ("Reposted",)
    assert data.description == ""


def test_tweets_treats_quote_tweets_as_originals_and_labels_them(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Given - Nitter titles a quote tweet "RT @other" but links the profile status
    entries = feedparser.parse(FEED).entries
    entries[0]["title"] = "RT @other: quoted text"
    entries[0]["summary"] = "<p>RT @other: quoted text</p>"
    entries[0]["link"] = "https://nitter.kareem.one/opencode/status/111#m"
    strategy = TweetsStrategy()
    monkeypatch.setattr(
        strategy._rss,
        "fetch_entries",
        lambda _url: (entries, "OpenCode / @opencode"),
    )

    # When
    filtered, _title = strategy.fetch_entries(
        "https://nitter.kareem.one/opencode/rss",
    )

    # Then - the quote tweet is an original post, not a retweet, and is relabeled
    ids = [strategy.get_entry_id(entry) for entry in filtered]
    assert "111" in ids
    data = strategy.get_entry_data(filtered[0])
    assert data.title == "Quoted @other: quoted text"
    assert data.description == ""


def test_tweets_excludes_legacy_retweets(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Given - a legacy "RT @other" entry that links the original author's status
    entries = feedparser.parse(FEED).entries
    entries[0]["title"] = "RT @other: retweeted text"
    entries[0]["link"] = "https://nitter.kareem.one/other/status/111#m"

    # When
    strategy = TweetsStrategy()
    monkeypatch.setattr(
        strategy._rss,
        "fetch_entries",
        lambda _url: (entries, "OpenCode / @opencode"),
    )
    filtered, _title = strategy.fetch_entries(
        "https://nitter.kareem.one/opencode/rss",
    )

    # Then - the transport label confirms it is a retweet
    assert "111" not in [strategy.get_entry_id(entry) for entry in filtered]


def test_tweets_uses_link_card_without_repeating_tweet(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Given
    entries = feedparser.parse(FEED).entries
    entries[0]["title"] = "Check this"
    entries[0]["summary"] = (
        "<p>Check this</p>"
        "<hr />"
        "<b>Link</b><br />"
        "<b>Card title</b>"
        "<p>Card description</p>"
        '<footer>— <a href="http://nitter.kareem.one/opencode/status/111#m">'
        "http://nitter.kareem.one/opencode/status/111#m</a></footer>"
    )
    strategy = TweetsStrategy()
    monkeypatch.setattr(
        strategy._rss,
        "fetch_entries",
        lambda _url: (entries, "OpenCode / @opencode"),
    )

    # When
    filtered, _title = strategy.fetch_entries(
        "https://nitter.kareem.one/opencode/rss",
    )

    # Then
    data = strategy.get_entry_data(filtered[0])
    assert data.title == "Check this"
    assert data.description == "Card title\n\nCard description"
    assert "Check this" not in data.description
    assert "Link" not in data.description
    assert "status" not in data.description


def test_tweets_cleans_nitter_labels_and_status_links(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Given
    entries = feedparser.parse(FEED).entries
    entries[0]["summary"] = (
        "<p>Caption</p>"
        '<a href="http://nitter.kareem.one/opencode/status/111#m">Video</a>'
        '<img src="http://nitter.kareem.one/pic/media%2Fphoto.jpg" />'
        " http://nitter.kareem.one/opencode/status/111#m"
    )
    strategy = TweetsStrategy()
    monkeypatch.setattr(
        strategy._rss,
        "fetch_entries",
        lambda _url: (entries, "OpenCode / @opencode"),
    )

    # When
    filtered, _title = strategy.fetch_entries(
        "https://nitter.kareem.one/opencode/rss",
    )

    # Then
    description = strategy.get_entry_data(filtered[0]).description
    assert description == "Caption"
    assert "Video" not in description
    assert "status" not in description


def test_tweets_repairs_nitter_separator_artifacts(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Given
    entries = feedparser.parse(FEED).entries
    entries[0]["summary"] = "<p>1M context \ufffd Multimodal \ufffd ZDR</p>"
    strategy = TweetsStrategy()
    monkeypatch.setattr(
        strategy._rss,
        "fetch_entries",
        lambda _url: (entries, "OpenCode / @opencode"),
    )

    # When
    filtered, _title = strategy.fetch_entries(
        "https://nitter.kareem.one/opencode/rss",
    )

    # Then
    description = strategy.get_entry_data(filtered[0]).description
    assert description == "1M context · Multimodal · ZDR"
    assert "\ufffd" not in description


def test_tweets_uses_media_fallback_title(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Given
    entries = feedparser.parse(FEED).entries
    entries[0]["title"] = ""
    entries[0]["summary"] = (
        '<img src="http://nitter.kareem.one/pic/media%2Fphoto.jpg" />'
    )
    strategy = TweetsStrategy()
    monkeypatch.setattr(
        strategy._rss,
        "fetch_entries",
        lambda _url: (entries, "OpenCode / @opencode"),
    )

    # When
    filtered, _title = strategy.fetch_entries(
        "https://nitter.kareem.one/opencode/rss",
    )

    # Then
    assert strategy.get_entry_data(filtered[0]).title == TWEETS_MEDIA_TITLE


def test_tweets_upgrades_http_links_and_drops_media_fragments(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Given
    entries = feedparser.parse(FEED).entries
    entries[0]["link"] = "http://nitter.kareem.one/opencode/status/111#m"
    strategy = TweetsStrategy()
    monkeypatch.setattr(
        strategy._rss,
        "fetch_entries",
        lambda _url: (entries, "OpenCode / @opencode"),
    )

    # When
    filtered, _title = strategy.fetch_entries(
        "https://nitter.kareem.one/opencode/rss",
    )

    # Then
    assert strategy.get_entry_data(filtered[0]).link == (
        "https://x.com/opencode/status/111"
    )


def test_tweets_keeps_link_when_id_is_not_numeric(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Given
    entries = feedparser.parse(FEED).entries
    entries[0]["id"] = "https://nitter.kareem.one/opencode/status/111#m"
    strategy = TweetsStrategy()
    monkeypatch.setattr(
        strategy._rss,
        "fetch_entries",
        lambda _url: (entries, "OpenCode / @opencode"),
    )

    # When
    filtered, _title = strategy.fetch_entries(
        "https://nitter.kareem.one/opencode/rss",
    )

    # Then
    assert strategy.get_entry_data(filtered[0]).link == (
        "https://x.com/opencode/status/111"
    )


def test_tweets_uses_fallback_label_when_feed_title_is_empty(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Given
    strategy = _strategy(monkeypatch, title="")

    # When
    _filtered, title = strategy.fetch_entries(
        "https://nitter.kareem.one/opencode/rss",
    )

    # Then
    assert title == TWEETS_FALLBACK_LABEL


def test_tweets_fails_over_to_another_nitter_instance(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Given
    entries = feedparser.parse(FEED).entries
    strategy = TweetsStrategy()
    calls: list[str] = []

    def fetch(url: str) -> tuple[list[object], str]:
        calls.append(url)
        if len(calls) == 1:
            raise FeedFetchError(
                "RSS",
                "HTTPError",
                status_code=429,
                retryable=True,
            )
        return entries, "OpenCode / @opencode"

    monkeypatch.setattr(strategy._rss, "fetch_entries", fetch)

    # When
    filtered, title = strategy.fetch_entries(
        "https://nitter.kareem.one/opencode/rss",
    )

    # Then
    assert title == "OpenCode / @opencode"
    assert len(calls) == 2
    assert calls[0] == "https://nitter.kareem.one/opencode/rss"
    assert calls[1] != calls[0]
    assert urlsplit(calls[1]).path == "/opencode/rss"
    assert [strategy.get_entry_id(entry) for entry in filtered] == [
        "111",
        "555",
        "666",
        "777",
        "888",
    ]


def test_tweets_raises_the_last_error_when_every_instance_fails(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Given
    strategy = TweetsStrategy()
    errors: list[FeedFetchError] = []

    def fetch(_url: str) -> tuple[list[object], str]:
        error = FeedFetchError("RSS", "HTTPError", status_code=503, retryable=True)
        errors.append(error)
        raise error

    monkeypatch.setattr(strategy._rss, "fetch_entries", fetch)

    # When / Then
    with pytest.raises(FeedFetchError) as caught:
        strategy.fetch_entries("https://nitter.kareem.one/opencode/rss")
    assert caught.value is errors[-1]
    assert len(errors) > 1


@pytest.mark.parametrize("status_code", [403, 404])
def test_tweets_fails_over_when_an_instance_rejects_the_profile(
    monkeypatch: pytest.MonkeyPatch,
    status_code: int,
) -> None:
    # Given - a 403 or 404 can be instance-local, not a profile-level failure
    entries = feedparser.parse(FEED).entries
    strategy = TweetsStrategy()
    calls: list[str] = []

    def fetch(url: str) -> tuple[list[object], str]:
        calls.append(url)
        if len(calls) == 1:
            raise FeedFetchError("RSS", "HTTPError", status_code=status_code)
        return entries, "OpenCode / @opencode"

    monkeypatch.setattr(strategy._rss, "fetch_entries", fetch)

    # When
    filtered, title = strategy.fetch_entries(
        "https://nitter.kareem.one/opencode/rss",
    )

    # Then - the next Nitter instance is tried instead of aborting the feed
    assert title == "OpenCode / @opencode"
    assert len(calls) == 2
    assert calls[1] != calls[0]
    assert [strategy.get_entry_id(entry) for entry in filtered] == [
        "111",
        "555",
        "666",
        "777",
        "888",
    ]


def test_tweets_fails_over_when_an_instance_serves_a_bot_check_page(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Given - the first instance answers with HTML that is not a feed
    entries = feedparser.parse(FEED).entries
    strategy = TweetsStrategy()
    calls: list[str] = []

    def fetch(url: str) -> tuple[list[object], str]:
        calls.append(url)
        if len(calls) == 1:
            raise FeedFetchError("RSS", "SAXParseException")
        return entries, "OpenCode / @opencode"

    monkeypatch.setattr(strategy._rss, "fetch_entries", fetch)

    # When
    _filtered, title = strategy.fetch_entries("https://nitter.netbub.com/opencode/rss")

    # Then
    assert title == "OpenCode / @opencode"
    assert len(calls) == 2


def test_tweets_does_not_fail_over_on_an_oversized_response(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Given - every instance would serve the same oversized feed
    strategy = TweetsStrategy()
    calls: list[str] = []

    def fetch(url: str) -> tuple[list[object], str]:
        calls.append(url)
        raise FeedFetchError("RSS", "ResponseTooLarge")

    monkeypatch.setattr(strategy._rss, "fetch_entries", fetch)

    # When / Then
    with pytest.raises(FeedFetchError):
        strategy.fetch_entries("https://nitter.netbub.com/opencode/rss")
    assert len(calls) == 1


def test_tweets_does_not_fail_over_on_profile_level_errors(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Given a non-instance-local 410 is a profile-level failure
    strategy = TweetsStrategy()
    calls: list[str] = []
    error = FeedFetchError("RSS", "HTTPError", status_code=410)

    def fetch(url: str) -> tuple[list[object], str]:
        calls.append(url)
        raise error

    monkeypatch.setattr(strategy._rss, "fetch_entries", fetch)

    # When / Then
    with pytest.raises(FeedFetchError) as caught:
        strategy.fetch_entries("https://nitter.kareem.one/opencode/rss")
    assert caught.value is error
    assert calls == ["https://nitter.kareem.one/opencode/rss"]


def test_candidate_urls_keeps_malformed_port_url_unchanged() -> None:
    url = "https://nitter.kareem.one:abc/opencode/rss"

    assert _candidate_urls(url) == (url,)


def test_tweets_propagates_shutdown_without_failing_over(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Given
    strategy = TweetsStrategy()
    calls: list[str] = []

    def fetch(url: str) -> tuple[list[object], str]:
        calls.append(url)
        raise FeedFetchInterruptedError

    monkeypatch.setattr(strategy._rss, "fetch_entries", fetch)

    # When / Then
    with pytest.raises(FeedFetchInterruptedError):
        strategy.fetch_entries("https://nitter.kareem.one/opencode/rss")
    assert len(calls) == 1


class _StepClock:
    def __init__(self) -> None:
        self.now = 0.0

    def __call__(self) -> float:
        return self.now


def test_tweets_starts_with_the_instance_that_last_answered(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Given - the configured instance rate-limits, a fallback answers
    entries = feedparser.parse(FEED).entries
    strategy = TweetsStrategy()
    calls: list[str] = []

    def fetch(url: str) -> tuple[list[object], str]:
        calls.append(url)
        if urlsplit(url).hostname != "nitter.netbub.com":
            raise FeedFetchError("RSS", "HTTPError", status_code=429, retryable=True)
        return entries, "OpenCode / @opencode"

    monkeypatch.setattr(strategy._rss, "fetch_entries", fetch)
    strategy.fetch_entries("https://nitter.mie.foundation/opencode/rss")
    calls.clear()

    # When - another profile on the same configured instance is scanned
    strategy.fetch_entries("https://nitter.mie.foundation/sst_dev/rss")

    # Then - the working instance is tried first
    assert calls == ["https://nitter.netbub.com/sst_dev/rss"]


def test_tweets_tries_cooling_instances_last_until_cooldown_expires(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Given
    entries = feedparser.parse(FEED).entries
    clock = _StepClock()
    strategy = TweetsStrategy(instances=NitterInstancePreference(clock))
    failing = {"nitter.kareem.one"}
    calls: list[str] = []

    def fetch(url: str) -> tuple[list[object], str]:
        calls.append(url)
        if urlsplit(url).hostname in failing:
            raise FeedFetchError("RSS", "HTTPError", status_code=429, retryable=True)
        return entries, "OpenCode / @opencode"

    monkeypatch.setattr(strategy._rss, "fetch_entries", fetch)
    strategy.fetch_entries("https://nitter.kareem.one/opencode/rss")
    working = calls[-1]
    failing.add(urlsplit(working).hostname or "")
    calls.clear()

    # When - the preferred instance fails too, then the cooldown expires
    strategy.fetch_entries("https://nitter.kareem.one/opencode/rss")
    during_cooldown = list(calls)
    calls.clear()
    failing.clear()
    clock.now += NITTER_INSTANCE_COOLDOWN_SECONDS + 1
    strategy.fetch_entries("https://nitter.kareem.one/opencode/rss")

    # Then - failed instances move behind healthy ones, then become eligible
    assert during_cooldown[0] == working
    assert urlsplit(during_cooldown[-1]).hostname not in {
        "nitter.kareem.one",
        urlsplit(working).hostname,
    }
    assert "https://nitter.kareem.one/opencode/rss" not in during_cooldown
    assert calls == [during_cooldown[-1]]


def test_instance_preference_caps_retry_after_cooldown() -> None:
    # Given
    clock = _StepClock()
    preference = NitterInstancePreference(clock)
    candidates = ("https://a.test/x/rss", "https://b.test/x/rss")

    # When
    preference.record_failure(
        candidates[0],
        FeedFetchError("RSS", "HTTPError", status_code=429, retry_after=86_400.0),
    )
    clock.now = MAX_NITTER_INSTANCE_COOLDOWN_SECONDS + 1

    # Then
    assert preference.order(candidates) == candidates


def test_tweets_continue_a_clipped_heading_in_the_body() -> None:
    # Given one long line with no sentence break
    entry = feedparser.parse(FEED).entries[0]
    words = [f"word{index}" for index in range(60)]
    text = " ".join(words)
    entry["title"] = text
    entry["summary"] = f"<p>{text}</p>"

    # When
    data = TweetsStrategy().get_entry_data(entry)

    # Then the body picks up where the heading stops, with no repeated words
    assert data.title.endswith("…")
    heading_words = data.title.removesuffix("…").split()
    assert heading_words == words[: len(heading_words)]
    assert data.description == "…" + " ".join(words[len(heading_words) :])


def test_x_status_link_needs_a_status_segment_under_i_web() -> None:
    assert _x_status_link("https://nitter.test/i/web/foo/123") is None
    assert (
        _x_status_link("https://nitter.test/i/web/status/123")
        == "https://x.com/i/web/status/123"
    )


def _profile(*items: tuple[str, str, datetime]) -> bytes:
    """Build a profile feed from (ID, title, original date), newest first."""
    body = "".join(
        f"<item><title>{title}</title>"
        f"<link>https://nitter.netbub.com/someone/status/{tweet_id}#m</link>"
        f"<guid>{tweet_id}</guid>"
        f"<pubDate>{date:%a, %d %b %Y %H:%M:%S} GMT</pubDate></item>"
        for tweet_id, title, date in items
    )
    return (
        f'<rss version="2.0"><channel><title>T</title>{body}</channel></rss>'
    ).encode()


def _ages(
    strategy: TweetsStrategy,
    monkeypatch: pytest.MonkeyPatch,
    profile: bytes,
    recorded: set[str],
) -> dict[str, int]:
    """Scan a profile feed and return how many whole days old each card is."""
    response = requests.Response()
    response.status_code = 200
    response.headers["Content-Type"] = "application/rss+xml"
    response.raw = BytesIO(profile)
    monkeypatch.setattr(requests, "get", lambda *_args, **_kwargs: response)
    url = "https://nitter.netbub.com/stelasync/with_replies/rss"
    strategy.restore_position(url, lambda: recorded)
    entries, _title = strategy.fetch_entries(url)
    ages: dict[str, int] = {}
    for entry in entries:
        timestamp = strategy.get_entry_data(entry).timestamp
        assert timestamp is not None
        age = datetime.now(UTC) - datetime.fromisoformat(timestamp)
        ages[str(strategy.get_entry_id(entry))] = age.days
    return ages


def _days_ago(days: int) -> datetime:
    return datetime.now(UTC) - timedelta(days=days, minutes=5)


def test_tweets_date_a_retweet_by_its_place_in_the_listing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    strategy = TweetsStrategy(include_retweets=True, include_pinned=True)
    profile = _profile(
        ("1", "Pinned: hello", _days_ago(400)),
        ("2", "RT by @stelasync: old original", _days_ago(300)),
        ("3", "Recorded tweet", _days_ago(6)),
        ("4", "RT by @stelasync: another old original", _days_ago(200)),
        ("5", "Older tweet", _days_ago(8)),
        ("6", "RT by @stelasync: oldest", _days_ago(100)),
    )

    ages = _ages(strategy, monkeypatch, profile, {"1", "3"})

    # Above every recorded entry: new. Below: as recent as what follows it.
    assert ages == {"1": 400, "2": 0, "3": 6, "4": 8, "5": 8, "6": 100}


def test_tweets_do_not_call_a_listing_without_recorded_entries_new(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    strategy = TweetsStrategy(include_retweets=True)
    profile = _profile(
        ("2", "RT by @stelasync: old original", _days_ago(300)),
        ("3", "RT by @stelasync: older original", _days_ago(310)),
    )

    assert _ages(strategy, monkeypatch, profile, {"99"}) == {"2": 300, "3": 310}


def test_tweets_keep_an_undelivered_retweet_new(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    strategy = TweetsStrategy(include_retweets=True)
    profile = _profile(
        ("1", "RT by @stelasync: delivered", _days_ago(300)),
        ("2", "RT by @stelasync: failed", _days_ago(310)),
        ("3", "Recorded tweet", _days_ago(320)),
    )

    assert _ages(strategy, monkeypatch, profile, {"3"})["2"] == 0
    assert _ages(strategy, monkeypatch, profile, {"1", "3"})["2"] == 0


def test_tweets_refused_by_every_instance_do_not_pause_the_feed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    strategy = TweetsStrategy()

    def refuse(_url: str) -> None:
        raise FeedFetchError("RSS", "HTTPError", status_code=403)

    monkeypatch.setattr(strategy._rss, "fetch_entries", refuse)

    with pytest.raises(FeedFetchError, match="AllInstancesRefused") as error:
        strategy.fetch_entries("https://nitter.netbub.com/stelasync/rss")

    assert error.value.status_code is None


@pytest.mark.parametrize(
    ("title", "summary", "expected"),
    [
        ("RT by @stelasync: Image", "", "Retweeted @someone"),
        ("Image", "", "Media tweet"),
        ("R to @friend: Video", "", "R to @friend: Media tweet"),
        ("RT by @stelasync: Image", "Image of a cat", "Image"),
    ],
)
def test_tweets_name_a_tweet_that_has_no_text(
    title: str,
    summary: str,
    expected: str,
) -> None:
    entry = feedparser.FeedParserDict(
        title=title,
        link="https://nitter.netbub.com/someone/status/1#m",
        id="1",
        summary=f'{summary}<img src="https://pbs.twimg.com/media/a.jpg" />',
    )

    data = TweetsStrategy(include_retweets=True).get_entry_data(entry)

    assert data.title == expected
    assert data.image_url == "https://pbs.twimg.com/media/a.jpg"
