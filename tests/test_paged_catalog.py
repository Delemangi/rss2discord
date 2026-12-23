import pytest

from rss2discord.fetch_errors import FeedFetchError
from rss2discord.providers.paged_catalog import PagedCatalog
from rss2discord.transports.paced_scan import PacedScan, PacedScanLimits

REDIRECT = FeedFetchError("Example", "InvalidRedirect")
LIMITS = PacedScanLimits(
    label="Example",
    max_seconds=60.0,
    max_bytes=1_000,
    max_response_bytes=1_000,
    accept="text/html",
)
CATALOG = PagedCatalog[str](
    label="Example",
    page_url=lambda base_url, number: f"{base_url}?p={number}",
    parse_products=str.split,
    product_id=lambda product: product,
    max_products=5,
    page_delay=0.2,
)


def read(
    monkeypatch: pytest.MonkeyPatch,
    *pages: bytes | FeedFetchError,
) -> tuple[tuple[str, ...], list[str]]:
    requested: list[str] = []

    def fetch(_scan: PacedScan, url: str) -> bytes:
        requested.append(url)
        page = pages[len(requested) - 1]
        if isinstance(page, FeedFetchError):
            raise page
        return page

    monkeypatch.setattr(PacedScan, "fetch", fetch)
    scan = PacedScan(LIMITS, lambda: False, lambda _seconds: None)
    return CATALOG.read(scan, "https://example.com", max_pages=9), requested


@pytest.mark.parametrize(
    "past_the_end",
    [b"", b"c", b"a b", REDIRECT],
    ids=["empty", "last page again", "first page again", "redirect"],
)
def test_reading_stops_after_the_last_page(
    monkeypatch: pytest.MonkeyPatch,
    past_the_end: bytes | FeedFetchError,
) -> None:
    products, requested = read(monkeypatch, b"a b", b"b c", past_the_end)

    assert products == ("a", "b", "c")
    assert requested == [f"https://example.com?p={number}" for number in (1, 2, 3)]


@pytest.mark.parametrize(
    ("pages", "cause"),
    [
        ((REDIRECT,), "InvalidRedirect"),
        ((b"a", FeedFetchError("Example", "HTTPError", status_code=503)), "HTTPError"),
        ((b"a b c d e f",), "ProductLimitExceeded"),
    ],
)
def test_a_listing_that_cannot_be_read_fails(
    monkeypatch: pytest.MonkeyPatch,
    pages: tuple[bytes | FeedFetchError, ...],
    cause: str,
) -> None:
    with pytest.raises(FeedFetchError) as caught:
        read(monkeypatch, *pages)

    assert caught.value.cause_type == cause
