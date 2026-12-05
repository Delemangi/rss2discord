from collections.abc import Callable, MutableMapping
from typing import Final

from rss2discord.discord.client import SleepCallback
from rss2discord.providers.pazar3.scope import PAZAR3_LABEL
from rss2discord.retries import FeedFetchInterruptedError
from rss2discord.transports.base import FeedFetchError

PAZAR3_REQUEST_INTERVAL_SECONDS: Final = 20.0


class Pazar3RequestPacer:
    """Coordinate Pazar3 pacing and its host-wide visitor cookies."""

    def __init__(
        self,
        monotonic: Callable[[], float],
        cookies: MutableMapping[str, str] | None = None,
    ) -> None:
        self._monotonic = monotonic
        self._next_request_at: float | None = None
        self.cookies: MutableMapping[str, str] = cookies if cookies is not None else {}

    def wait(
        self,
        sleep: SleepCallback,
        is_shutdown_requested: Callable[[], bool],
        deadline: float | None = None,
    ) -> None:
        if is_shutdown_requested():
            raise FeedFetchInterruptedError
        now = self._monotonic()
        if deadline is not None and now >= deadline:
            raise FeedFetchError(PAZAR3_LABEL, "ScanTimeLimitExceeded")
        if self._next_request_at is not None and now < self._next_request_at:
            if deadline is not None and self._next_request_at >= deadline:
                raise FeedFetchError(PAZAR3_LABEL, "ScanTimeLimitExceeded")
            self._sleep_until_request(sleep, is_shutdown_requested, now, deadline)
        if is_shutdown_requested():
            raise FeedFetchInterruptedError
        self._next_request_at = self._monotonic() + PAZAR3_REQUEST_INTERVAL_SECONDS

    def defer(self, seconds: float) -> None:
        """Push the next request out to the server's retry window."""
        if seconds <= 0:
            return
        now = self._monotonic()
        self._next_request_at = max(self._next_request_at or now, now + seconds)

    def _sleep_until_request(
        self,
        sleep: SleepCallback,
        is_shutdown_requested: Callable[[], bool],
        now: float,
        deadline: float | None,
    ) -> None:
        if self._next_request_at is None:
            return
        if not sleep(self._next_request_at - now):
            raise FeedFetchInterruptedError
        if is_shutdown_requested():
            raise FeedFetchInterruptedError
        if deadline is not None and self._monotonic() >= deadline:
            raise FeedFetchError(PAZAR3_LABEL, "ScanTimeLimitExceeded")
