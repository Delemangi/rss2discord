"""Budgeted Bright Data client for the newest posts of one subreddit."""

import json
import logging
import os
import time
from collections.abc import Callable, Mapping
from datetime import UTC, datetime
from typing import Any, ClassVar, Final, Protocol

import requests
from pydantic import BaseModel, ConfigDict, ValidationError

from rss2discord.fetch_errors import FeedFetchError
from rss2discord.providers.brightdata.bounds import (
    BRIGHTDATA_API_KEY_ENV,
    BRIGHTDATA_API_ORIGIN,
    BRIGHTDATA_FETCH_DATASET,
    BRIGHTDATA_LABEL,
    BRIGHTDATA_MAX_POLLS,
    BRIGHTDATA_MONTHLY_CREDIT_LIMIT,
    BRIGHTDATA_PAGE_ATTEMPTS,
    BRIGHTDATA_POLL_SECONDS,
    BRIGHTDATA_REDDIT_LISTING_URL,
    BRIGHTDATA_REQUEST_SECONDS,
    BRIGHTDATA_STREAM_CHUNK_BYTES,
    BRIGHTDATA_USAGE_PAGE_SIZE,
    MAX_BRIGHTDATA_RESPONSE_BYTES,
)
from rss2discord.providers.brightdata.parser import parse_reddit_listing
from rss2discord.providers.reddit.models import RedditPage
from rss2discord.providers.reddit.scope import RedditScope
from rss2discord.retries import FeedFetchInterruptedError
from rss2discord.transports.bounded_http import read_bounded_content

_FINISHED_STATUSES: Final = frozenset({"ready", "failed", "canceled"})

logger = logging.getLogger(__name__)


def _blocking_sleep(seconds: float) -> bool:
    time.sleep(seconds)
    return True


class _Snapshot(BaseModel):
    """One collection job and the number of records it returned."""

    model_config: ClassVar[ConfigDict] = ConfigDict(extra="ignore")

    id: str
    dataset_size: int | None = None
    errors: int | None = None

    @property
    def credits(self) -> int:
        # Failed and unfinished jobs may be free, but counting them can only
        # stop us earlier.
        return max(1, (self.dataset_size or 0) + (self.errors or 0))


class BrightDataSession(Protocol):
    """Minimal HTTP session surface used by the Bright Data client."""

    def request(
        self,
        method: str,
        url: str,
        *,
        params: Mapping[str, str | int],
        json: object,
        headers: Mapping[str, str],
        timeout: float,
        stream: bool,
        allow_redirects: bool,
    ) -> Any: ...  # noqa: ANN401


class BrightDataRedditClient:
    """Collect a subreddit's newest posts without exceeding the free tier."""

    def __init__(
        self,
        *,
        session: BrightDataSession | None = None,
        api_key: str | None = None,
        is_shutdown_requested: Callable[[], bool] = lambda: False,
        sleep: Callable[[float], bool] = _blocking_sleep,
        now: Callable[[], datetime] = lambda: datetime.now(UTC),
        monthly_limit: int = BRIGHTDATA_MONTHLY_CREDIT_LIMIT,
    ) -> None:
        self._session = session
        self._api_key = api_key
        self._is_shutdown_requested = is_shutdown_requested
        self._sleep = sleep
        self._now = now
        self._monthly_limit = monthly_limit

    def fetch_listing(
        self,
        scope: RedditScope,
        *,
        after: str | None = None,
        count: int = 0,
    ) -> RedditPage:
        """Read the newest posts; older pages are never requested."""
        del after, count
        if scope.sort != "new":
            raise FeedFetchError(BRIGHTDATA_LABEL, "UnsupportedSort")
        if self._is_shutdown_requested():
            raise FeedFetchInterruptedError
        url = BRIGHTDATA_REDDIT_LISTING_URL.format(subreddit=scope.subreddit)
        for _ in range(BRIGHTDATA_PAGE_ATTEMPTS):
            self._require_budget()
            posts = parse_reddit_listing(
                _page_html(self._collect(self._trigger(url))),
                scope.subreddit,
            )
            if posts:
                return RedditPage(posts=posts, after=None)
            logger.info("Bright Data returned no posts for r/%s", scope.subreddit)
        # An adult subreddit, a login wall, or a changed page layout.
        raise FeedFetchError(BRIGHTDATA_LABEL, "NoReadablePosts")

    def _require_budget(self) -> None:
        month_start = self._now().astimezone(UTC).strftime("%Y-%m-01")
        used = 0
        listed = 0
        while used < self._monthly_limit:
            payload = self._request(
                "GET",
                "/snapshots",
                params={
                    "from_date": month_start,
                    "skip": listed,
                    "limit": BRIGHTDATA_USAGE_PAGE_SIZE,
                },
            )
            if not isinstance(payload, list):
                raise FeedFetchError(BRIGHTDATA_LABEL, "InvalidUsage")
            try:
                snapshots = [_Snapshot.model_validate(item) for item in payload]
            except ValidationError:
                raise FeedFetchError(BRIGHTDATA_LABEL, "InvalidUsage") from None
            used += sum(snapshot.credits for snapshot in snapshots)
            listed += len(snapshots)
            if len(snapshots) < BRIGHTDATA_USAGE_PAGE_SIZE:
                break
        logger.info("Bright Data credits used this month: %d", used)
        if used >= self._monthly_limit:
            raise FeedFetchError(BRIGHTDATA_LABEL, "MonthlyLimitReached")

    def _trigger(self, url: str) -> str:
        payload = self._request(
            "POST",
            "/trigger",
            params={"dataset_id": BRIGHTDATA_FETCH_DATASET, "include_errors": "true"},
            body={"input": [{"url": url}]},
        )
        snapshot_id = payload.get("snapshot_id") if isinstance(payload, dict) else None
        if not isinstance(snapshot_id, str) or not snapshot_id.isidentifier():
            raise FeedFetchError(BRIGHTDATA_LABEL, "InvalidResponse")
        return snapshot_id

    def _collect(self, snapshot_id: str) -> list[Any]:
        for _ in range(BRIGHTDATA_MAX_POLLS):
            if not self._sleep(BRIGHTDATA_POLL_SECONDS):
                raise FeedFetchInterruptedError
            if self._is_shutdown_requested():
                raise FeedFetchInterruptedError
            try:
                records = self._finished_records(snapshot_id)
            except FeedFetchError as error:
                # The page is already paid for, so keep asking for it.
                if not error.retryable:
                    raise
                continue
            if records is not None:
                return records
        raise FeedFetchError(BRIGHTDATA_LABEL, "JobTimeLimitExceeded")

    def _finished_records(self, snapshot_id: str) -> list[Any] | None:
        progress = self._request("GET", f"/progress/{snapshot_id}", retryable=True)
        status = progress.get("status") if isinstance(progress, dict) else None
        if status not in _FINISHED_STATUSES:
            return None
        if status != "ready":
            raise FeedFetchError(BRIGHTDATA_LABEL, "JobFailed")
        records = self._request(
            "GET",
            f"/snapshot/{snapshot_id}",
            params={"format": "json"},
            retryable=True,
        )
        # A finished job can still be packaging its file.
        return records if isinstance(records, list) else None

    def _request(
        self,
        method: str,
        path: str,
        *,
        params: Mapping[str, str | int] | None = None,
        body: object = None,
        retryable: bool = False,
    ) -> Any:  # noqa: ANN401
        """Send one request; only free status requests may be retried."""
        send = self._session.request if self._session is not None else requests.request
        try:
            with send(
                method,
                f"{BRIGHTDATA_API_ORIGIN}{path}",
                params=params or {},
                json=body,
                headers={"Authorization": f"Bearer {self._resolved_api_key()}"},
                timeout=BRIGHTDATA_REQUEST_SECONDS,
                stream=True,
                allow_redirects=False,
            ) as response:
                status = response.status_code
                if not 200 <= status < 300:
                    raise FeedFetchError(
                        BRIGHTDATA_LABEL,
                        "HTTPError",
                        status_code=status,
                        retryable=retryable and (status == 429 or status >= 500),
                    )
                content = read_bounded_content(
                    response,
                    label=BRIGHTDATA_LABEL,
                    max_bytes=MAX_BRIGHTDATA_RESPONSE_BYTES,
                    chunk_bytes=BRIGHTDATA_STREAM_CHUNK_BYTES,
                )
        except requests.RequestException as error:
            raise FeedFetchError(
                BRIGHTDATA_LABEL,
                type(error).__name__,
                retryable=retryable,
            ) from None
        try:
            return json.loads(content)
        except UnicodeDecodeError, json.JSONDecodeError:
            raise FeedFetchError(BRIGHTDATA_LABEL, "InvalidJson") from None

    def _resolved_api_key(self) -> str:
        api_key = self._api_key
        if api_key is None:
            api_key = os.environ.get(BRIGHTDATA_API_KEY_ENV, "")
        api_key = api_key.strip()
        if not api_key:
            raise FeedFetchError(BRIGHTDATA_LABEL, "MissingApiKey")
        return api_key


def _page_html(records: list[Any]) -> str:
    record = records[0] if len(records) == 1 else None
    page = record.get("page_html") if isinstance(record, dict) else None
    if not isinstance(page, str) or not page:
        raise FeedFetchError(BRIGHTDATA_LABEL, "PageUnavailable")
    return page
