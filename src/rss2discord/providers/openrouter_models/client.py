"""Bounded OpenRouter model catalog client."""

import json
from collections.abc import Callable
from urllib.parse import urlsplit

from pydantic import ValidationError

from rss2discord.fetch_errors import FeedFetchError
from rss2discord.providers.openrouter_models.bounds import (
    MAX_OPENROUTER_RESPONSE_BYTES,
    OPENROUTER_HOST,
    OPENROUTER_LABEL,
    OPENROUTER_MODELS_PATH,
)
from rss2discord.providers.openrouter_models.models import (
    OpenRouterModel,
    OpenRouterModelsResponse,
)
from rss2discord.retries import (
    FeedFetchInterruptedError,
    FetchRetryPolicy,
)
from rss2discord.transports.paced_scan import fetch_bounded

FetchBytes = Callable[[str], bytes]


class OpenRouterModelsClient:
    """Fetch and validate the public OpenRouter model catalog."""

    def __init__(self, fetch: FetchBytes | None = None) -> None:
        self._fetch = fetch or _fetch_content

    def fetch_models(self, url: str) -> tuple[OpenRouterModel, ...]:
        validate_openrouter_models_url(url)
        return _parse_models(self._fetch(url))

    def fetch_catalog(
        self,
        url: str,
        *,
        retry_policy: FetchRetryPolicy | None = None,
        is_shutdown_requested: Callable[[], bool] = lambda: False,
    ) -> tuple[OpenRouterModel, ...]:
        """Fetch the catalog through the shared price-monitor interface."""
        if is_shutdown_requested():
            raise FeedFetchInterruptedError

        def operation() -> tuple[OpenRouterModel, ...]:
            return self.fetch_models(url)

        return (
            retry_policy.execute(operation) if retry_policy is not None else operation()
        )


def validate_openrouter_models_url(url: str) -> str:
    try:
        parsed = urlsplit(url)
        port = parsed.port
    except ValueError:
        raise FeedFetchError(OPENROUTER_LABEL, "InvalidUrl") from None
    if (
        parsed.scheme != "https"
        or parsed.hostname != OPENROUTER_HOST
        or port not in {None, 443}
        or parsed.path != OPENROUTER_MODELS_PATH
        or parsed.query
        or parsed.username is not None
        or parsed.password is not None
        or parsed.fragment
    ):
        raise FeedFetchError(OPENROUTER_LABEL, "InvalidUrl")
    return url


def _fetch_content(url: str) -> bytes:
    return fetch_bounded(
        url,
        label=OPENROUTER_LABEL,
        max_bytes=MAX_OPENROUTER_RESPONSE_BYTES,
    )


def _parse_models(content: bytes) -> tuple[OpenRouterModel, ...]:
    try:
        payload = json.loads(content)
        response = OpenRouterModelsResponse.model_validate(payload)
    except json.JSONDecodeError, UnicodeDecodeError, ValidationError:
        raise FeedFetchError(OPENROUTER_LABEL, "InvalidResponse") from None
    if not response.data:
        raise FeedFetchError(OPENROUTER_LABEL, "InvalidResponse")
    return response.data
