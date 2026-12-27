"""Bright Data Reddit client budget, collection, and page parsing evidence."""

import json
from datetime import UTC, datetime
from typing import Any

import pytest
import requests

from rss2discord.fetch_errors import FeedFetchError
from rss2discord.models import EntryData
from rss2discord.providers.brightdata.bounds import BRIGHTDATA_MAX_POLLS
from rss2discord.providers.brightdata.client import BrightDataRedditClient
from rss2discord.providers.reddit.scope import RedditScope
from rss2discord.providers.reddit.strategy import RedditStrategy
from rss2discord.retries import FeedFetchInterruptedError
from tests.reddit_helpers import FakeResponse

NOW = datetime(2026, 12, 24, 12, tzinfo=UTC)
SCOPE = RedditScope(subreddit="mkd", sort="new")
JOB = {"snapshot_id": "sd_1"}
READY = {"status": "ready"}


def card(
    post_id: str = "t3_a",
    kind: str = "text",
    inner: str = "",
    **attrs: str,
) -> str:
    values = {
        "id": post_id,
        "permalink": f"/r/mkd/comments/{post_id[3:]}/title/",
        "content-href": f"https://www.reddit.com/r/mkd/comments/{post_id[3:]}/title/",
        "created-timestamp": "2026-12-24T11:40:14.908000+0000",
        "domain": "self.mkd",
        "post-title": "Title",
        "post-type": kind,
        "author": "author",
        "subreddit-name": "mkd",
        **{key.replace("_", "-"): value for key, value in attrs.items()},
    }
    attributes = " ".join(f'{key}="{value}"' for key, value in values.items())
    return f"<shreddit-post {attributes}>{inner}</shreddit-post>"


def body(content: str) -> str:
    return f'<div property="schema:articleBody">{content}</div>'


class ApiSession:
    """Replay JSON payloads, statuses, or exceptions in request order."""

    def __init__(self, *replies: object) -> None:
        self.replies = list(replies)
        self.calls: list[tuple[str, str, dict[str, Any]]] = []

    def request(self, method: str, url: str, **kwargs: Any) -> FakeResponse:  # noqa: ANN401
        self.calls.append((method, url.rsplit("/v3", 1)[1], kwargs))
        reply = self.replies.pop(0)
        if isinstance(reply, Exception):
            raise reply
        if isinstance(reply, int):
            return FakeResponse(reply)
        return FakeResponse(200, json.dumps(reply).encode())


def make_client(session: ApiSession, **kwargs: Any) -> BrightDataRedditClient:  # noqa: ANN401
    kwargs.setdefault("api_key", "key")
    kwargs.setdefault("sleep", lambda _seconds: True)
    return BrightDataRedditClient(session=session, now=lambda: NOW, **kwargs)


def scan(*cards: str) -> ApiSession:
    return ApiSession([], JOB, READY, [{"page_html": "".join(cards)}])


def read_cards(*cards: str) -> dict[str, EntryData]:
    strategy = RedditStrategy(
        client=make_client(scan(*cards)),
        show_engagement=False,
        filter_removed=True,
        max_pages=1,
    )
    entries, title = strategy.fetch_entries("https://www.reddit.com/r/mkd/new")
    assert title == "r/mkd"
    return {str(entry.name): strategy.get_entry_data(entry) for entry in entries}


def test_scan_fetches_one_listing_page() -> None:
    # Given
    session = scan(
        "<shreddit-ad-post id='t3_ad'></shreddit-ad-post>",
        card("t3_new"),
        card("t3_other", subreddit_name="elsewhere"),
        card("t3_undated", created_timestamp=""),
        card("t3_old"),
    )

    # When
    page = make_client(session).fetch_listing(SCOPE)

    # Then
    assert [post.name for post in page.posts] == ["t3_new", "t3_old"]
    assert page.after is None
    assert [(method, path) for method, path, _ in session.calls] == [
        ("GET", "/snapshots"),
        ("POST", "/trigger"),
        ("GET", "/progress/sd_1"),
        ("GET", "/snapshot/sd_1"),
    ]
    assert session.calls[0][2]["params"]["from_date"] == "2026-12-01"
    assert session.calls[1][2]["json"] == {
        "input": [
            {
                "url": "https://www.reddit.com/svc/shreddit/"
                "community-more-posts/new/?name=mkd",
            },
        ],
    }
    assert session.calls[1][2]["headers"] == {"Authorization": "Bearer key"}


def test_scan_stops_at_the_monthly_limit() -> None:
    # Given
    full = [{"id": "a", "dataset_size": 1, "errors": 0}] * 1_000
    failed = [{"id": "b", "errors": 1}, {"id": "c"}]
    session = ApiSession(full, failed)
    client = make_client(session, monthly_limit=1_002)

    # When
    with pytest.raises(FeedFetchError) as caught:
        client.fetch_listing(SCOPE)

    # Then
    assert caught.value.cause_type == "MonthlyLimitReached"
    assert [call[2]["params"]["skip"] for call in session.calls] == [0, 1_000]


def test_scan_may_use_the_last_credit() -> None:
    # Given
    session = scan(card())
    session.replies[0] = [{"id": "a", "dataset_size": 4_899, "errors": 0}]

    # When / Then
    assert len(make_client(session).fetch_listing(SCOPE).posts) == 1


@pytest.mark.parametrize("usage", [{"error": "x"}, [{"dataset_size": 1}], 500])
def test_scan_spends_nothing_when_usage_is_unknown(usage: object) -> None:
    # Given
    session = ApiSession(usage)
    client = make_client(session)

    # When
    with pytest.raises(FeedFetchError) as caught:
        client.fetch_listing(SCOPE)

    # Then
    assert not caught.value.retryable
    assert len(session.calls) == 1


def test_collection_survives_temporary_status_failures() -> None:
    # Given
    session = ApiSession(
        [],
        JOB,
        requests.ConnectionError(),
        {"status": "running"},
        503,
        READY,
        {"status": "building"},
        READY,
        [{"page_html": card()}],
    )

    # When / Then
    assert len(make_client(session).fetch_listing(SCOPE).posts) == 1


@pytest.mark.parametrize(
    ("replies", "cause"),
    [
        ([requests.Timeout()], "Timeout"),
        ([500], "HTTPError"),
        ([{"error": "x"}], "InvalidResponse"),
        ([{"snapshot_id": "../x"}], "InvalidResponse"),
        ([JOB, {"status": "failed"}], "JobFailed"),
        ([JOB, 401], "HTTPError"),
        ([JOB, READY, [{"error": "captcha"}]], "PageUnavailable"),
        ([JOB, READY, []], "PageUnavailable"),
        (
            [JOB, *[{"status": "running"}] * BRIGHTDATA_MAX_POLLS],
            "JobTimeLimitExceeded",
        ),
    ],
)
def test_failed_jobs_are_not_started_twice(replies: list[object], cause: str) -> None:
    # Given
    session = ApiSession([], *replies)
    client = make_client(session)

    # When
    with pytest.raises(FeedFetchError) as caught:
        client.fetch_listing(SCOPE)

    # Then
    assert caught.value.cause_type == cause
    assert not caught.value.retryable
    assert [method for method, _, _ in session.calls].count("POST") == 1


def test_a_page_without_posts_is_fetched_once_more() -> None:
    # Given
    empty = [[], JOB, READY, [{"page_html": "<p>Welcome to Reddit</p>"}]]
    recovered = ApiSession(*empty, *scan(card()).replies)
    failing = ApiSession(*empty, *empty)
    failing_client = make_client(failing)

    # When / Then
    assert len(make_client(recovered).fetch_listing(SCOPE).posts) == 1
    with pytest.raises(FeedFetchError, match="NoReadablePosts"):
        failing_client.fetch_listing(SCOPE)
    assert [method for method, _, _ in failing.calls].count("POST") == 2


def test_the_second_page_respects_the_monthly_limit() -> None:
    # Given
    session = scan("<p>Welcome to Reddit</p>")
    session.replies.append([{"id": "a", "dataset_size": 4_900, "errors": 0}])
    client = make_client(session)

    # When / Then
    with pytest.raises(FeedFetchError, match="MonthlyLimitReached"):
        client.fetch_listing(SCOPE)


def test_shutdown_interrupts_the_wait() -> None:
    # Given
    client = make_client(scan(card()), sleep=lambda _seconds: False)

    # When / Then
    with pytest.raises(FeedFetchInterruptedError):
        client.fetch_listing(SCOPE)


def test_api_key_comes_from_the_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    # Given
    monkeypatch.setenv("BRIGHTDATA_API_KEY", " env-key ")
    session = scan(card())

    # When
    make_client(session, api_key=None).fetch_listing(SCOPE)

    # Then
    assert session.calls[0][2]["headers"] == {"Authorization": "Bearer env-key"}
    monkeypatch.delenv("BRIGHTDATA_API_KEY")
    client = make_client(ApiSession(), api_key=None)
    with pytest.raises(FeedFetchError, match="MissingApiKey"):
        client.fetch_listing(SCOPE)


def test_text_posts_keep_their_paragraphs_and_flair() -> None:
    # When
    flair = "<shreddit-post-flair> Question </shreddit-post-flair>"
    content = body("<p> One &lt;tag&gt; </p><p>Two</p><ul><li><p>Three</p></li></ul>")
    post = read_cards(card("t3_a", inner=flair + content))["t3_a"]

    # Then
    assert post.description == "One <tag>\n\nTwo\n\nThree"
    assert post.categories == ("Question",)
    assert post.link == "https://www.reddit.com/r/mkd/comments/a/title/"
    assert post.author == "author"
    assert post.timestamp == "2026-12-24T11:40:14.908000+00:00"


def test_media_and_link_posts_match_the_reddit_cards() -> None:
    # Given
    image = "https://i.redd.it/a.jpeg"
    pages = "".join(
        f'<li slot="page-{n}"><img {attr}="https://preview.redd.it/{n}.jpeg?s=1">'
        f'<zoomable-img><img {attr}="https://i.redd.it/{n}.jpeg"></zoomable-img></li>'
        for n, attr in ((1, "src"), (2, "data-lazy-src"))
    )
    gallery = f"<gallery-carousel><ul>{pages}</ul></gallery-carousel>"
    parent = "/r/HistorySnap/comments/zz/original/"

    # When
    cards = read_cards(
        card("t3_image", "image", content_href=image),
        card("t3_gallery", "gallery", gallery),
        card(
            "t3_link",
            "link",
            content_href="https://example.com/x?a=1&amp;b=2",
            domain="example.com",
        ),
        card("t3_cross", "crosspost", gallery, content_href=parent),
        card("t3_crosstext", "crosspost", body("<p>Hi</p>"), content_href=parent),
    )

    # Then
    full_size = ("https://i.redd.it/1.jpeg", "https://i.redd.it/2.jpeg")
    assert cards["t3_image"].image_urls == (image,)
    assert cards["t3_gallery"].image_urls == full_size
    assert cards["t3_link"].link == "https://example.com/x?a=1&b=2"
    assert cards["t3_link"].discussion_url == (
        "https://www.reddit.com/r/mkd/comments/link/title/"
    )
    assert cards["t3_link"].source_metrics[0].value == "example.com"
    assert cards["t3_cross"].image_urls == full_size
    assert cards["t3_cross"].title == "Title"
    assert cards["t3_cross"].discussion_url == f"https://www.reddit.com{parent}"
    assert cards["t3_cross"].discussion_label == "r/HistorySnap"
    assert cards["t3_crosstext"].description == "Hi"


def test_adult_spoiler_and_deleted_posts_are_skipped() -> None:
    # When
    cards = read_cards(
        card("t3_a"),
        card("t3_b", nsfw=""),
        card("t3_c", spoiler=""),
        card("t3_d", author="[deleted]"),
        card(
            "t3_e",
            inner='<shreddit-blurred-container reason="spoiler">'
            "</shreddit-blurred-container>",
        ),
    )

    # Then
    assert list(cards) == ["t3_a"]


def test_other_sorts_send_no_request() -> None:
    # Given
    session = ApiSession()
    client = make_client(session)
    scope = RedditScope(subreddit="mkd", sort="hot")

    # When / Then
    with pytest.raises(FeedFetchError, match="UnsupportedSort"):
        client.fetch_listing(scope)
    assert not session.calls
