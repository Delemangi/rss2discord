import pytest

from rss2discord.providers.pazar3 import http as pazar3_http
from rss2discord.providers.pazar3.pacing import Pazar3RequestPacer
from rss2discord.transports import FeedFetchError, listing_http
from tests.pazar3_helpers import RecordingGet, StubResponse, page_request, scan_budget


def fetch_with(
    monkeypatch: pytest.MonkeyPatch,
    get: RecordingGet,
    *,
    budget_bytes: int = 6_291_456,
) -> tuple[bytes, list[float]]:
    monkeypatch.setattr(listing_http, "create_listing_session", lambda: get)
    waits: list[float] = []
    pacer = Pazar3RequestPacer(lambda: 100.0)

    def record_sleep(seconds: float) -> bool:
        waits.append(seconds)
        return True

    return (
        pazar3_http.fetch_pazar3_page(
            page_request(),
            scan_budget(bytes_remaining=budget_bytes),
            pacer,
            record_sleep,
            lambda: False,
        ),
        waits,
    )


def test_pazar3_http_fetches_public_html_with_explicit_headers(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    get = RecordingGet([StubResponse(b"<html>page</html>")])

    content, waits = fetch_with(monkeypatch, get)

    assert content == b"<html>page</html>"
    assert waits == []
    assert get.urls == [page_request().url]
    assert get.allow_redirects == [False]
    assert get.headers[0]["Accept"] == "text/html"


@pytest.mark.parametrize("status_code", [200, 403])
def test_pazar3_http_classifies_cf_challenge_from_header_only(
    monkeypatch: pytest.MonkeyPatch,
    status_code: int,
) -> None:
    get = RecordingGet(
        [
            StubResponse(
                b"<html><div id='challenge-platform'></div></html>",
                status_code=status_code,
                headers={"cf-mitigated": "challenge"},
            ),
        ],
    )

    with pytest.raises(FeedFetchError) as fetch_error:
        fetch_with(monkeypatch, get)

    assert fetch_error.value.cause_type == "AccessChallenge"
    assert fetch_error.value.status_code == status_code
    assert not fetch_error.value.retryable
    assert "challenge-platform" not in str(fetch_error.value)


def test_pazar3_http_does_not_classify_challenge_platform_html_without_header(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    content = b"<html><div id='challenge-platform'></div></html>"

    fetched_content, waits = fetch_with(
        monkeypatch,
        RecordingGet([StubResponse(content)]),
    )

    assert fetched_content == content
    assert waits == []


def test_pazar3_http_keeps_ordinary_forbidden_response_as_http_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    get = RecordingGet([StubResponse(b"forbidden", status_code=403)])

    with pytest.raises(FeedFetchError) as fetch_error:
        fetch_with(monkeypatch, get)

    assert fetch_error.value.cause_type == "HTTPError"
    assert fetch_error.value.status_code == 403
    assert not fetch_error.value.retryable


def test_pazar3_http_preserves_retryable_server_error_metadata(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    get = RecordingGet(
        [StubResponse(b"busy", status_code=503, headers={"Retry-After": "2.5"})],
    )

    with pytest.raises(FeedFetchError) as fetch_error:
        fetch_with(monkeypatch, get)

    assert fetch_error.value.cause_type == "HTTPError"
    assert fetch_error.value.status_code == 503
    assert fetch_error.value.retryable
    assert fetch_error.value.retry_after == 2.5


def test_pazar3_http_reuses_visitor_cookie_after_a_503(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    get = RecordingGet(
        [
            StubResponse(
                b"busy",
                status_code=503,
                headers={
                    "Retry-After": "30",
                    "Set-Cookie": (
                        "VisitorCookie=abc123|||; domain=www.pazar3.mk; "
                        "expires=Wed, 05-Dec-2085 22:48:46 GMT; "
                        "path=/; secure; HttpOnly"
                    ),
                },
            ),
            StubResponse(b"<html>page</html>"),
        ],
    )
    now = [100.0]
    pacer = Pazar3RequestPacer(lambda: now[0])
    waits: list[float] = []

    def record_sleep(seconds: float) -> bool:
        waits.append(seconds)
        now[0] += seconds
        return True

    monkeypatch.setattr(listing_http, "create_listing_session", lambda: get)
    request = page_request()

    with pytest.raises(FeedFetchError) as fetch_error:
        pazar3_http.fetch_pazar3_page(
            request,
            scan_budget(),
            pacer,
            record_sleep,
            lambda: False,
        )

    assert fetch_error.value.retry_after == 30.0
    assert pacer.cookies == {"VisitorCookie": "abc123|||"}
    assert "Cookie" not in get.headers[0]

    content = pazar3_http.fetch_pazar3_page(
        request,
        scan_budget(),
        pacer,
        record_sleep,
        lambda: False,
    )

    assert content == b"<html>page</html>"
    assert get.headers[1]["Cookie"] == "VisitorCookie=abc123|||"
    assert waits == [20.0]


def test_pazar3_http_rejects_response_over_byte_limit(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    get = RecordingGet(
        [StubResponse(b"", chunks=(b"a" * 1_500_000, b"b" * 1_000_000))],
    )

    with pytest.raises(FeedFetchError) as fetch_error:
        fetch_with(monkeypatch, get)

    assert fetch_error.value.cause_type == "ResponseTooLarge"


def test_pazar3_http_paces_every_redirect_request(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    target = page_request().url
    get = RecordingGet(
        [
            StubResponse(b"redirect", status_code=302, headers={"Location": target}),
            StubResponse(b"page", url=target),
        ],
    )
    now = [100.0]
    pacer = Pazar3RequestPacer(lambda: now[0])
    waits: list[float] = []

    def record_sleep(seconds: float) -> bool:
        waits.append(seconds)
        now[0] += seconds
        return True

    monkeypatch.setattr(listing_http, "create_listing_session", lambda: get)

    content = pazar3_http.fetch_pazar3_page(
        page_request(),
        scan_budget(),
        pacer,
        record_sleep,
        lambda: False,
    )

    assert content == b"page"
    assert waits == [20.0]
    assert get.urls == [target, target]


def test_pazar3_http_rejects_pacing_wait_beyond_attempt_deadline(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    target = page_request().url
    get = RecordingGet(
        [StubResponse(b"redirect", status_code=302, headers={"Location": target})],
    )
    now = [100.0]
    pacer = Pazar3RequestPacer(lambda: now[0])
    waits: list[float] = []
    monkeypatch.setattr(listing_http, "create_listing_session", lambda: get)
    monkeypatch.setattr(pazar3_http.time, "monotonic", lambda: now[0])

    def record_sleep(seconds: float) -> bool:
        waits.append(seconds)
        return True

    request = page_request()
    budget = scan_budget(expires_at=105.0)
    with pytest.raises(FeedFetchError) as fetch_error:
        pazar3_http.fetch_pazar3_page(
            request,
            budget,
            pacer,
            record_sleep,
            lambda: False,
        )

    assert fetch_error.value.cause_type == "ScanTimeLimitExceeded"
    assert waits == []
    assert get.urls == [target]
