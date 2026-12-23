"""Bounded Hetzner server-auction JSON traversal."""

import json
import logging
from collections.abc import Callable, Mapping

from pydantic import ValidationError

from rss2discord.fetch_errors import FeedFetchError
from rss2discord.providers.hetzner_auction.bounds import (
    HETZNER_AUCTION_LABEL,
    HETZNER_AUCTION_URL,
    MAX_HETZNER_RESPONSE_BYTES,
    MAX_HETZNER_SERVERS,
)
from rss2discord.providers.hetzner_auction.models import (
    HetznerAuctionFilters,
    HetznerAuctionServer,
)
from rss2discord.transports.paced_scan import fetch_bounded

logger = logging.getLogger(__name__)

FetchBytes = Callable[[str], bytes]


class HetznerAuctionCatalogClient:
    """Fetch and filter the public Hetzner auction listing feed."""

    def __init__(self, fetch: FetchBytes | None = None) -> None:
        self._fetch = fetch or _fetch_content

    def fetch_servers(self, url: str) -> tuple[HetznerAuctionServer, ...]:
        filters = HetznerAuctionFilters.from_url(url)
        content = self._fetch(HETZNER_AUCTION_URL)
        return _parse_servers(content, filters)


def _fetch_content(url: str) -> bytes:
    return fetch_bounded(
        url,
        label=HETZNER_AUCTION_LABEL,
        max_bytes=MAX_HETZNER_RESPONSE_BYTES,
    )


def _parse_servers(
    content: bytes,
    filters: HetznerAuctionFilters,
) -> tuple[HetznerAuctionServer, ...]:
    try:
        payload = json.loads(content)
    except json.JSONDecodeError, UnicodeDecodeError:
        raise FeedFetchError(HETZNER_AUCTION_LABEL, "InvalidResponse") from None
    if not isinstance(payload, Mapping):
        raise FeedFetchError(HETZNER_AUCTION_LABEL, "InvalidResponse")
    raw_servers = payload.get("server")
    if not isinstance(raw_servers, list):
        raise FeedFetchError(HETZNER_AUCTION_LABEL, "InvalidResponse")
    if len(raw_servers) > MAX_HETZNER_SERVERS:
        raise FeedFetchError(HETZNER_AUCTION_LABEL, "ResponseTooLarge")
    if not raw_servers:
        raise FeedFetchError(HETZNER_AUCTION_LABEL, "EmptyResponse")

    valid = 0
    matched: list[HetznerAuctionServer] = []
    for raw_server in raw_servers:
        if not isinstance(raw_server, Mapping):
            continue
        try:
            server = HetznerAuctionServer.model_validate(raw_server)
        except ValidationError:
            continue
        valid += 1
        if filters.matches(server):
            matched.append(server)
    if valid == 0:
        raise FeedFetchError(HETZNER_AUCTION_LABEL, "InvalidResponse")
    logger.info(
        "Hetzner auction listings=%d valid=%d matched=%d",
        len(raw_servers),
        valid,
        len(matched),
    )
    return tuple(matched)
