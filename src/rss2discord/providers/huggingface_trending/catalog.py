"""Fetch Hugging Face's trending models from its public API."""

from __future__ import annotations

import time
from collections.abc import Callable
from typing import Final

from pydantic import TypeAdapter, ValidationError

from rss2discord.fetch_errors import FeedFetchError
from rss2discord.providers.huggingface_trending.bounds import (
    HUGGINGFACE_API_URL,
    HUGGINGFACE_TRENDING_LABEL,
    HUGGINGFACE_TRENDING_URL,
    MAX_HUGGINGFACE_RESPONSE_BYTES,
    MAX_HUGGINGFACE_SCAN_SECONDS,
)
from rss2discord.providers.huggingface_trending.models import TrendingModel
from rss2discord.providers.tolerant_items import TolerantItems, valid_items
from rss2discord.transports.paced_scan import PacedScan, PacedScanLimits

SCAN_LIMITS: Final = PacedScanLimits(
    label=HUGGINGFACE_TRENDING_LABEL,
    max_seconds=MAX_HUGGINGFACE_SCAN_SECONDS,
    max_bytes=MAX_HUGGINGFACE_RESPONSE_BYTES,
    max_response_bytes=MAX_HUGGINGFACE_RESPONSE_BYTES,
    accept="application/json",
)
_MODELS: Final[TypeAdapter[tuple[TrendingModel | None, ...]]] = TypeAdapter(
    TolerantItems[TrendingModel],
)


class HuggingFaceTrendingClient:
    def __init__(self, sleep: Callable[[float], None] = time.sleep) -> None:
        self._sleep = sleep

    def fetch_models(
        self,
        url: str,
        is_shutdown_requested: Callable[[], bool] = lambda: False,
    ) -> tuple[TrendingModel, ...]:
        """Return trending models in rank order, without repackaged copies."""
        if url != HUGGINGFACE_TRENDING_URL:
            raise FeedFetchError(HUGGINGFACE_TRENDING_LABEL, "InvalidUrl")
        scan = PacedScan(SCAN_LIMITS, is_shutdown_requested, self._sleep)
        return parse_trending_models(scan.fetch(HUGGINGFACE_API_URL))


def parse_trending_models(content: bytes) -> tuple[TrendingModel, ...]:
    try:
        models = valid_items(_MODELS.validate_json(content))
    except ValidationError:
        raise FeedFetchError(HUGGINGFACE_TRENDING_LABEL, "InvalidResponse") from None
    if not models:
        raise FeedFetchError(HUGGINGFACE_TRENDING_LABEL, "EmptyCatalog")
    return tuple(
        {model.id: model for model in models if not model.is_repackaged}.values(),
    )
