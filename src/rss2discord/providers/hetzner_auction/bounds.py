"""Immutable request and response limits for the Hetzner auction feed."""

from typing import Final

HETZNER_AUCTION_LABEL: Final = "Hetzner Auction"
HETZNER_AUCTION_HOST: Final = "www.hetzner.com"
HETZNER_AUCTION_PATH: Final = "/_resources/app/data/app/live_data_sb.json"
HETZNER_AUCTION_URL: Final = f"https://{HETZNER_AUCTION_HOST}{HETZNER_AUCTION_PATH}"
MAX_HETZNER_RESPONSE_BYTES: Final = 5 * 1024 * 1024
MAX_HETZNER_SERVERS: Final = 1_000
