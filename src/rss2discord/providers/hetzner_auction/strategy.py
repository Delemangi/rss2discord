"""Hetzner server-auction discovery strategy."""

from collections import Counter
from datetime import UTC, datetime
from decimal import ROUND_FLOOR, Decimal
from typing import final, override

from rss2discord.models import EntryData, EntryId, SourceMetric
from rss2discord.providers.hetzner_auction.bounds import HETZNER_AUCTION_LABEL
from rss2discord.providers.hetzner_auction.catalog import (
    HetznerAuctionCatalogClient,
)
from rss2discord.providers.hetzner_auction.models import HetznerAuctionServer
from rss2discord.transports.base import ScraperStrategy

HETZNER_AUCTION_PRICE_BUCKET_EUR = Decimal(5)


@final
class HetznerAuctionStrategy(ScraperStrategy):
    """Discover matching Hetzner auction servers."""

    seed_existing_on_first_fetch = True
    # Version 2 quantizes prices to five-euro buckets, so the current window
    # must be rebaselined instead of replaying every exact-price ID.
    entry_id_scheme_version = 2

    def __init__(self, client: HetznerAuctionCatalogClient | None = None) -> None:
        self._client = client or HetznerAuctionCatalogClient()

    @override
    def fetch_entries(self, url: str) -> tuple[list[HetznerAuctionServer], str]:
        return list(self._client.fetch_servers(url)), HETZNER_AUCTION_LABEL

    @override
    def get_entry_id(self, entry: HetznerAuctionServer) -> EntryId:
        return EntryId(f"{entry.id}:{_price_bucket(entry.prices.monthly.eur)}")

    @override
    def get_entry_data(self, entry: HetznerAuctionServer) -> EntryData:
        hardware = entry.hardware
        price = entry.prices.monthly.eur
        price_text = _price_text(price)
        ram = f"{hardware.ram.size} GB"
        if hardware.ram.ecc:
            ram += " ECC"
        # The title already names the CPU, RAM and price; the metrics carry
        # only what it leaves out.
        metrics = [
            SourceMetric(label="Storage", value=_storage_summary(entry)),
            SourceMetric(label="Location", value=entry.details.datacenter.name),
        ]
        if entry.prices.fixed:
            metrics.append(SourceMetric(label="Pricing", value="Fixed price"))
        else:
            next_cut = _next_cut(entry)
            if next_cut is not None:
                metrics.append(SourceMetric(label="Next price cut", value=next_cut))
        return EntryData(
            title=f"{hardware.cpu.name} · {ram} · €{price_text}/mo",
            link=f"https://www.hetzner.com/sb/?freetext={entry.id}",
            description="",
            author="Hetzner",
            # The auction lists no listing date. The scan time stands in for
            # it: the age filter skips entries without any timestamp.
            timestamp=datetime.now(UTC).isoformat(),
            source_metrics=tuple(metrics),
        )


def _price_text(price: Decimal) -> str:
    return format(price.normalize(), "f")


def _price_bucket(price: Decimal) -> str:
    """Quantize a price so automatic one-euro cuts do not create new entries."""
    bucket = (price / HETZNER_AUCTION_PRICE_BUCKET_EUR).to_integral_value(
        rounding=ROUND_FLOOR,
    ) * HETZNER_AUCTION_PRICE_BUCKET_EUR
    return format(bucket.normalize(), "f")


def _storage_summary(entry: HetznerAuctionServer) -> str:
    storage = entry.hardware.storage
    if storage.disks:
        # "480 GB SSD; 480 GB SSD" reads better as two of one disk.
        counts = Counter(storage.disks)
        return " + ".join(
            disk if count == 1 else f"{count}× {disk}" for disk, count in counts.items()
        )
    return f"{storage.amount}× {storage.size} GB"


def _next_cut(entry: HetznerAuctionServer) -> str | None:
    timestamp = entry.timer.reduce_next_timestamp
    if timestamp is None:
        return None
    try:
        moment = datetime.fromtimestamp(timestamp, UTC)
    except OSError, OverflowError, ValueError:
        return None
    return f"<t:{int(moment.timestamp())}:R>"
