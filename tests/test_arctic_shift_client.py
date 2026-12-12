"""Arctic Shift client query, parsing, and failure evidence."""

from pathlib import Path
from typing import Any

import pytest

from rss2discord.fetch_errors import FeedFetchError
from rss2discord.providers.arctic_shift.bounds import (
    ARCTIC_SHIFT_PAGE_RETRY_DELAYS_SECONDS,
    ARCTIC_SHIFT_RATE_LIMIT_BACKOFF_SECONDS,
    ARCTIC_SHIFT_USER_AGENT,
)
from rss2discord.providers.arctic_shift.client import ArcticShiftClient
from rss2discord.providers.reddit.scope import RedditScope
from rss2discord.retries import FeedFetchInterruptedError
from tests.reddit_helpers import FakeResponse, FakeSession

FIXTURE_DIR = Path(__file__).parent / "fixtures" / "arctic_shift"
SCOPE = RedditScope(subreddit="python", sort="new")


def fixture_bytes(name: str) -> bytes:
    return (FIXTURE_DIR / name).read_bytes()


class RecordingSleep:
    """Record requested waits and report a configurable shutdown result."""

    def __init__(self, *, completes: bool = True) -> None:
        self.calls: list[float] = []
        self._completes = completes

    def __call__(self, seconds: float) -> bool:
        self.calls.append(seconds)
        return self._completes


def make_client(
    session: FakeSession,
    **kwargs: Any,  # noqa: ANN401
) -> ArcticShiftClient:
    kwargs.setdefault("sleep", RecordingSleep())
    return ArcticShiftClient(session=session, **kwargs)


def test_fetch_listing_builds_the_newest_query() -> None:
    # Given
    session = FakeSession([FakeResponse(200, fixture_bytes("posts-page.json"))])
    client = make_client(session)

    # When
    page = client.fetch_listing(SCOPE)

    # Then
    assert [post.name for post in page.posts] == [
        "t3_stickied",
        "t3_nsfw",
        "t3_deleted_author",
        "t3_removed2",
        "t3_removed1",
        "t3_gallery1",
        "t3_image1",
        "t3_self1",
        "t3_link1",
    ]
    assert page.after is None
    method, url, kwargs = session.calls[0]
    assert method == "GET"
    assert url == "https://arctic-shift.photon-reddit.com/api/posts/search"
    assert kwargs["params"] == {"subreddit": "python", "limit": 100, "sort": "desc"}
    assert kwargs["headers"] == {"User-Agent": ARCTIC_SHIFT_USER_AGENT}
    assert kwargs["stream"] is True


def test_fetch_listing_sends_the_before_cursor() -> None:
    # Given
    session = FakeSession([FakeResponse(200, fixture_bytes("posts-page.json"))])
    client = make_client(session)

    # When
    client.fetch_listing(SCOPE, after="1700000000")

    # Then
    assert session.calls[0][2]["params"] == {
        "subreddit": "python",
        "limit": 100,
        "sort": "desc",
        "before": "1700000000",
    }


def test_fetch_listing_skips_malformed_posts_and_advances_the_cursor() -> None:
    # Given
    session = FakeSession(
        [FakeResponse(200, fixture_bytes("posts-page-malformed.json"))],
    )
    client = make_client(session, page_size=3)

    # When
    page = client.fetch_listing(SCOPE)

    # Then
    assert [post.name for post in page.posts] == ["t3_valid2", "t3_valid1"]
    assert page.after == "1700000001"


def test_fetch_listing_rejects_non_new_sorts_without_a_request() -> None:
    # Given
    session = FakeSession([])
    client = make_client(session)

    # When / Then
    with pytest.raises(FeedFetchError, match="UnsupportedSort"):
        client.fetch_listing(RedditScope(subreddit="python", sort="hot"))
    assert session.calls == []


def test_client_rejects_an_oversized_page_size() -> None:
    # When / Then
    with pytest.raises(ValueError, match="page_size"):
        ArcticShiftClient(session=FakeSession([]), page_size=101)


def test_fetch_listing_stops_before_a_request_when_shutdown() -> None:
    # Given
    session = FakeSession([])
    client = make_client(session, is_shutdown_requested=lambda: True)

    # When / Then
    with pytest.raises(FeedFetchInterruptedError):
        client.fetch_listing(SCOPE)
    assert session.calls == []


def test_fetch_listing_maps_429_to_a_retryable_rate_limit() -> None:
    # Given
    session = FakeSession([FakeResponse(429, b"", {"Retry-After": "12"})])
    client = make_client(session)

    # When / Then
    with pytest.raises(FeedFetchError) as info:
        client.fetch_listing(SCOPE)
    assert info.value.status_code == 429
    assert info.value.retryable is True
    assert info.value.retry_after == 12.0


def test_fetch_listing_parses_a_rate_limit_delta_but_ignores_an_epoch() -> None:
    # Given
    delta_session = FakeSession(
        [FakeResponse(429, b"", {"X-RateLimit-Reset": "30"})],
    )
    epoch_session = FakeSession(
        [FakeResponse(429, b"", {"X-RateLimit-Reset": "1795270531"})],
    )

    # When / Then
    delta_client = make_client(delta_session)
    epoch_client = make_client(epoch_session)
    with pytest.raises(FeedFetchError) as delta:
        delta_client.fetch_listing(SCOPE)
    with pytest.raises(FeedFetchError) as epoch:
        epoch_client.fetch_listing(SCOPE)
    assert delta.value.retry_after == 30.0
    assert epoch.value.retry_after is None


def test_fetch_listing_maps_5xx_to_retryable_and_4xx_to_permanent() -> None:
    # Given
    server_session = FakeSession([FakeResponse(503)])
    client_session = FakeSession([FakeResponse(404)])

    # When / Then
    retryable_client = make_client(server_session)
    permanent_client = make_client(client_session)
    with pytest.raises(FeedFetchError) as server:
        retryable_client.fetch_listing(SCOPE)
    with pytest.raises(FeedFetchError) as client:
        permanent_client.fetch_listing(SCOPE)
    assert server.value.retryable is True
    assert client.value.retryable is False


def test_fetch_listing_retries_a_rejected_page_before_succeeding() -> None:
    # Given
    session = FakeSession(
        [
            FakeResponse(422),
            FakeResponse(422),
            FakeResponse(200, fixture_bytes("posts-page.json")),
        ],
    )
    sleep = RecordingSleep()
    client = make_client(session, sleep=sleep)

    # When
    page = client.fetch_listing(SCOPE, after="1700000000")

    # Then
    assert len(page.posts) == 9
    assert sleep.calls == list(ARCTIC_SHIFT_PAGE_RETRY_DELAYS_SECONDS[:2])
    assert [call[2]["params"] for call in session.calls] == [
        {
            "subreddit": "python",
            "limit": 100,
            "sort": "desc",
            "before": "1700000000",
        },
    ] * 3


def test_fetch_listing_treats_422_as_retryable_after_page_retries() -> None:
    # Given
    attempts = len(ARCTIC_SHIFT_PAGE_RETRY_DELAYS_SECONDS) + 1
    session = FakeSession([FakeResponse(422)] * attempts)
    sleep = RecordingSleep()
    client = make_client(session, sleep=sleep)

    # When / Then
    with pytest.raises(FeedFetchError) as info:
        client.fetch_listing(SCOPE)
    assert info.value.status_code == 422
    assert info.value.retryable is True
    assert info.value.retry_after == ARCTIC_SHIFT_RATE_LIMIT_BACKOFF_SECONDS
    assert len(session.calls) == attempts
    assert sleep.calls == list(ARCTIC_SHIFT_PAGE_RETRY_DELAYS_SECONDS)


def test_fetch_listing_does_not_retry_other_failures_in_page() -> None:
    # Given
    session = FakeSession([FakeResponse(503)])
    sleep = RecordingSleep()
    client = make_client(session, sleep=sleep)

    # When / Then
    with pytest.raises(FeedFetchError) as info:
        client.fetch_listing(SCOPE)
    assert info.value.status_code == 503
    assert sleep.calls == []


def test_fetch_listing_stops_page_retries_on_shutdown() -> None:
    # Given
    session = FakeSession([FakeResponse(422)])
    sleep = RecordingSleep(completes=False)
    client = make_client(session, sleep=sleep)

    # When / Then
    with pytest.raises(FeedFetchInterruptedError):
        client.fetch_listing(SCOPE)
    assert len(session.calls) == 1


def test_fetch_listing_rejects_invalid_json() -> None:
    # Given
    session = FakeSession([FakeResponse(200, b"not-json")])
    client = make_client(session)

    # When / Then
    with pytest.raises(FeedFetchError, match="InvalidJson"):
        client.fetch_listing(SCOPE)


def test_fetch_listing_enforces_the_response_byte_cap() -> None:
    # Given
    session = FakeSession([FakeResponse(200, b"x" * 100)])
    client = make_client(session, max_response_bytes=10)

    # When / Then
    with pytest.raises(FeedFetchError, match="ResponseTooLarge"):
        client.fetch_listing(SCOPE)
