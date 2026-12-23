"""One bounded, paced multi-request catalog scan over plain HTTPS GETs."""

from __future__ import annotations

import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Final

import requests

from rss2discord.fetch_errors import FeedFetchError
from rss2discord.retries import FeedFetchInterruptedError, parse_retry_after
from rss2discord.transports.bounded_http import read_bounded_content

STREAM_CHUNK_BYTES: Final = 64 * 1024
DEFAULT_USER_AGENT: Final = (
    "rss2discord/0.1 (+https://github.com/Delemangi/rss2discord)"
)


@dataclass(frozen=True, slots=True)
class PacedScanLimits:
    """Fixed bounds and politeness settings for one provider's scans."""

    label: str
    max_seconds: float
    max_bytes: int
    max_response_bytes: int
    accept: str
    user_agent: str = DEFAULT_USER_AGENT
    response_seconds: float = 30.0
    # A throttled page is retried in place, so a scan never restarts from
    # page one while the site is still asking it to slow down.
    throttle_retries: int = 2
    max_throttle_delay: float = 120.0
    # Extra request headers a source needs, such as a tenant selector.
    extra_headers: tuple[tuple[str, str], ...] = ()


class PacedScan:
    """Shared deadline, byte budget, shutdown checks and throttle handling."""

    def __init__(
        self,
        limits: PacedScanLimits,
        is_shutdown_requested: Callable[[], bool],
        sleep: Callable[[float], None],
    ) -> None:
        self._limits = limits
        self._is_shutdown_requested = is_shutdown_requested
        self._sleep = sleep
        self._deadline = time.monotonic() + limits.max_seconds
        self._remaining_bytes = limits.max_bytes

    def fetch(self, url: str) -> bytes:
        """GET one URL, waiting out a short HTTP 429 and retrying it in place."""
        for attempt in range(self._limits.throttle_retries + 1):
            try:
                return self._request(url, timeout=self._request_timeout())
            except FeedFetchError as error:
                delay = self._throttle_delay(error, attempt)
                if delay is None:
                    raise
                self.pause(delay)
        raise AssertionError  # pragma: no cover - the loop returns or raises

    def pause(self, seconds: float) -> None:
        """Wait in short steps so a shutdown never waits out a long delay."""
        remaining = seconds
        while remaining > 0:
            if self._is_shutdown_requested():
                raise FeedFetchInterruptedError
            step = min(1.0, remaining)
            self._sleep(step)
            remaining -= step

    def _throttle_delay(self, error: FeedFetchError, attempt: int) -> float | None:
        delay = error.retry_after
        if error.status_code != 429 or attempt == self._limits.throttle_retries:
            return None
        if delay is None or delay > self._limits.max_throttle_delay:
            return None
        return delay if time.monotonic() + delay < self._deadline else None

    def _request_timeout(self) -> float:
        if self._is_shutdown_requested():
            raise FeedFetchInterruptedError
        remaining_seconds = self._deadline - time.monotonic()
        if remaining_seconds <= 0:
            raise FeedFetchError(self._limits.label, "ScanTimeLimitExceeded")
        return min(self._limits.response_seconds, remaining_seconds)

    def _request(self, url: str, *, timeout: float) -> bytes:
        label = self._limits.label
        try:
            with requests.get(
                url,
                headers={
                    "Accept": self._limits.accept,
                    "User-Agent": self._limits.user_agent,
                    **dict(self._limits.extra_headers),
                },
                timeout=timeout,
                stream=True,
                allow_redirects=False,
            ) as response:
                if 300 <= response.status_code < 400:
                    raise FeedFetchError(label, "InvalidRedirect")
                _check_response_status(response, label)
                content = read_bounded_content(
                    response,
                    label=label,
                    max_bytes=self._limits.max_response_bytes,
                    chunk_bytes=STREAM_CHUNK_BYTES,
                    remaining_bytes=self._remaining_bytes,
                )
        except (
            requests.ConnectionError,
            requests.Timeout,
            requests.exceptions.ChunkedEncodingError,
        ) as error:
            raise FeedFetchError(
                label,
                type(error).__name__,
                retryable=True,
            ) from None
        except requests.RequestException as error:
            raise FeedFetchError(label, type(error).__name__) from None
        self._remaining_bytes -= len(content)
        return content


def fetch_bounded(
    url: str,
    *,
    label: str,
    max_bytes: int,
    extra_headers: tuple[tuple[str, str], ...] = (),
) -> bytes:
    """GET one JSON document, leaving every retry to the caller."""
    limits = PacedScanLimits(
        label=label,
        max_seconds=30.0,
        max_bytes=max_bytes,
        max_response_bytes=max_bytes,
        accept="application/json",
        throttle_retries=0,
        extra_headers=extra_headers,
    )
    return PacedScan(limits, lambda: False, time.sleep).fetch(url)


def _check_response_status(response: requests.Response, label: str) -> None:
    try:
        response.raise_for_status()
    except requests.HTTPError:
        status = response.status_code
        raise FeedFetchError(
            label,
            "HTTPError",
            status_code=status,
            retryable=status in {408, 429} or 500 <= status < 600,
            retry_after=parse_retry_after(response.headers.get("Retry-After")),
        ) from None
