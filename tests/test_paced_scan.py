import pytest
import requests

from rss2discord.fetch_errors import FeedFetchError
from rss2discord.transports import paced_scan
from rss2discord.transports.paced_scan import fetch_bounded
from tests.fakes import StubResponse

URL = "https://api.example.com/items"


def install(
    monkeypatch: pytest.MonkeyPatch,
    result: StubResponse | Exception,
) -> list[dict[str, object]]:
    calls: list[dict[str, object]] = []

    def get(_url: str, **options: object) -> StubResponse:
        calls.append(options)
        if isinstance(result, Exception):
            raise result
        return result

    monkeypatch.setattr(paced_scan.requests, "get", get)
    return calls


def test_a_document_is_returned_with_the_extra_headers_sent(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls = install(monkeypatch, StubResponse(b"{}"))

    content = fetch_bounded(
        URL,
        label="Example",
        max_bytes=10,
        extra_headers=(("Authorization", "Bearer value"),),
    )

    assert content == b"{}"
    (options,) = calls
    headers = options["headers"]
    assert isinstance(headers, dict)
    assert headers["Authorization"] == "Bearer value"
    assert headers["Accept"] == "application/json"
    # A redirect must never forward the credentials to another host.
    assert options["allow_redirects"] is False


@pytest.mark.parametrize(
    ("result", "cause", "retryable"),
    [
        (StubResponse(b"", 302), "InvalidRedirect", False),
        (StubResponse(b"", 401), "HTTPError", False),
        (StubResponse(b"", 408), "HTTPError", True),
        (StubResponse(b"", 503), "HTTPError", True),
        (StubResponse(b"x" * 11), "ResponseTooLarge", False),
        (requests.ConnectionError("reset"), "ConnectionError", True),
        (
            requests.exceptions.ChunkedEncodingError("cut off"),
            "ChunkedEncodingError",
            True,
        ),
        (requests.exceptions.InvalidURL("bad"), "InvalidURL", False),
    ],
)
def test_failures_say_whether_a_retry_can_help(
    monkeypatch: pytest.MonkeyPatch,
    result: StubResponse | Exception,
    cause: str,
    retryable: bool,
) -> None:
    install(monkeypatch, result)

    with pytest.raises(FeedFetchError) as caught:
        fetch_bounded(URL, label="Example", max_bytes=10)

    assert caught.value.cause_type == cause
    assert caught.value.retryable is retryable


def test_throttling_is_left_to_the_caller(monkeypatch: pytest.MonkeyPatch) -> None:
    calls = install(monkeypatch, StubResponse(b"", 429, {"Retry-After": "5"}))

    with pytest.raises(FeedFetchError) as caught:
        fetch_bounded(URL, label="Example", max_bytes=10)

    assert caught.value.retry_after == 5
    assert len(calls) == 1
