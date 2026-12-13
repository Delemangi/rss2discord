from __future__ import annotations

import logging
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Final

from rss2discord.discord.client import SleepCallback
from rss2discord.models import EntryId
from rss2discord.providers.reklama5.http import (
    Reklama5ScanBudget,
    blocking_sleep,
    fetch_reklama5_page,
)
from rss2discord.providers.reklama5.parser import (
    Reklama5Listing,
    Reklama5Page,
    parse_reklama5_page,
)
from rss2discord.providers.reklama5.scope import (
    MAX_REKLAMA5_CATALOG_PAGES,
    REKLAMA5_LABEL,
    Reklama5SearchScope,
)
from rss2discord.retries import FeedFetchInterruptedError, FetchRetryPolicy
from rss2discord.transports.base import FeedFetchError

MAX_REKLAMA5_CATALOG_LISTINGS: Final = 10_000
type Reklama5CatalogClock = Callable[[], datetime]

logger = logging.getLogger(__name__)


class Reklama5CatalogClient:
    def __init__(
        self,
        clock: Reklama5CatalogClock | None = None,
        sleep: SleepCallback | None = None,
    ) -> None:
        self._clock = clock or (lambda: datetime.now(UTC))
        self._sleep = sleep or blocking_sleep

    def fetch_catalog(
        self,
        url: str,
        *,
        retry_policy: FetchRetryPolicy,
        is_shutdown_requested: Callable[[], bool],
    ) -> tuple[Reklama5Listing, ...]:
        scope = Reklama5SearchScope.from_url(url)
        return retry_policy.execute(
            lambda: self._scan_catalog(scope, is_shutdown_requested),
        )

    def _scan_catalog(
        self,
        scope: Reklama5SearchScope,
        is_shutdown_requested: Callable[[], bool],
    ) -> tuple[Reklama5Listing, ...]:
        budget = Reklama5ScanBudget.for_catalog()
        now = self._clock()
        if now.tzinfo is None or now.utcoffset() is None:
            raise FeedFetchError(REKLAMA5_LABEL, "InvalidClock")
        seen_ids: set[EntryId] = set()
        listings: dict[EntryId, Reklama5Listing] = {}
        expected_result_count: int | None = None
        organic_row_count = 0
        promoted_row_count = 0
        for page_number in range(1, MAX_REKLAMA5_CATALOG_PAGES + 1):
            if is_shutdown_requested():
                raise FeedFetchInterruptedError
            request = scope.catalog_page_request(page_number)
            page = parse_reklama5_page(
                fetch_reklama5_page(
                    request,
                    budget,
                    self._sleep,
                    is_shutdown_requested,
                ),
                request,
                now,
            )
            if expected_result_count is None:
                expected_result_count = page.result_count
            elif page.result_count != expected_result_count:
                raise FeedFetchError(
                    REKLAMA5_LABEL,
                    "ChangedResultCount",
                    retryable=True,
                )
            _validate_catalog_page(page, page_number, seen_ids)
            for listing in page.listings:
                listings.setdefault(listing.entry_id, listing)
            seen_ids.update(page.organic_ids)
            organic_row_count += page.organic_row_count
            promoted_row_count += page.promoted_row_count
            if page.terminal:
                _log_catalog_coverage(
                    organic_row_count,
                    promoted_row_count,
                    expected_result_count,
                    len(listings),
                    is_shutdown_requested,
                )
                return tuple(listings.values())
        raise FeedFetchError(REKLAMA5_LABEL, "PageLimitExceeded")


def _validate_catalog_page(
    page: Reklama5Page,
    page_number: int,
    seen_ids: set[EntryId],
) -> None:
    if page_number > 1 and page.organic_ids and page.organic_ids <= seen_ids:
        raise FeedFetchError(REKLAMA5_LABEL, "PaginationCycle", retryable=True)
    if not page.organic_ids and not page.terminal:
        raise FeedFetchError(REKLAMA5_LABEL, "EmptyNonTerminalPage", retryable=True)
    if len(seen_ids | page.organic_ids) > MAX_REKLAMA5_CATALOG_LISTINGS:
        raise FeedFetchError(REKLAMA5_LABEL, "ProductLimitExceeded")


REKLAMA5_COVERAGE_WARNING_RATIO: Final = 0.95


def _log_catalog_coverage(
    organic_row_count: int,
    promoted_row_count: int,
    expected_count: int,
    unique_count: int,
    is_shutdown_requested: Callable[[], bool],
) -> None:
    if is_shutdown_requested():
        raise FeedFetchInterruptedError
    observed_count = organic_row_count + promoted_row_count
    coverage = 1.0 if expected_count == 0 else observed_count / expected_count
    # The live result count drifts by a few rows during a scan; only a real
    # shortfall needs attention.
    log = logger.warning if coverage < REKLAMA5_COVERAGE_WARNING_RATIO else logger.info
    log(
        "Reklama5 best-effort catalog coverage: expected=%d organic=%d "
        "promoted=%d unique_ids=%d coverage=%.4f",
        expected_count,
        organic_row_count,
        promoted_row_count,
        unique_count,
        coverage,
    )
