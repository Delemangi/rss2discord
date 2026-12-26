"""Product names by shop, used to find the same product in other shops."""

import sqlite3
import time
from collections import Counter
from collections.abc import Iterable
from decimal import Decimal
from typing import Final
from urllib.parse import urlsplit

from rss2discord.models import PriceSnapshot, ShopOffer, ShopProduct
from rss2discord.product_matching import is_same_product, product_codes

# An offer not seen for this long may be gone from the shop.
MAX_OFFER_AGE_SECONDS: Final = 2 * 86_400
# A "model number" on more of one shop's products is a brand such as "A4Tech".
MAX_PRODUCTS_PER_CODE: Final = 6
# A larger gap is more often an accessory, a bundle, or a multipack.
MAX_PRICE_RATIO: Final = 2


class ShopProductRepository:
    def __init__(self, connection: sqlite3.Connection) -> None:
        self._connection = connection

    def known_shop_products(self, feed_id: str) -> frozenset[str]:
        rows = self._connection.execute(
            "SELECT product_id FROM shop_products WHERE feed_id = ?",
            (feed_id,),
        )
        return frozenset(product_id for (product_id,) in rows)

    def record_shop_products(
        self,
        feed_id: str,
        products: Iterable[ShopProduct],
    ) -> None:
        with self._connection:
            store_shop_products(self._connection, feed_id, products)

    def find_shop_offers(
        self,
        product: ShopProduct,
        snapshot: PriceSnapshot,
        *,
        now: int | None = None,
    ) -> tuple[ShopOffer, ...]:
        """Return each other shop's cheapest current offer, cheapest first."""
        own_shop = _shop_name(product.link)
        codes = sorted(product_codes(product.title))
        if not codes or own_shop is None:
            return ()
        oldest = (int(time.time()) if now is None else now) - MAX_OFFER_AGE_SECONDS
        placeholders = ", ".join("?" for _ in codes)
        rows = self._connection.execute(
            "SELECT codes.code, products.title, products.link, "  # noqa: S608
            "prices.amount, prices.formatted, "
            "prices.last_seen_at >= ? AND prices.available IS NOT 0 "
            "FROM shop_product_codes AS codes "
            "JOIN shop_products AS products USING (feed_id, product_id) "
            "JOIN price_snapshots AS prices USING (feed_id, product_id) "
            f"WHERE codes.code IN ({placeholders}) AND prices.currency = ?",
            (oldest, *codes, snapshot.currency),
        ).fetchall()
        found = [(_shop_name(row[2]), row) for row in rows]
        uses = Counter((shop, row[0]) for shop, row in found)
        offers: dict[str, ShopOffer] = {}
        for shop, (code, title, link, amount, formatted, is_current) in found:
            if (
                shop is None
                or shop == own_shop
                or not is_current
                or uses[shop, code] > MAX_PRODUCTS_PER_CODE
                or uses[own_shop, code] > MAX_PRODUCTS_PER_CODE
                or not _is_comparable(Decimal(amount), snapshot.amount)
                or not is_same_product(product.title, title)
            ):
                continue
            offer = ShopOffer(
                shop=shop,
                link=link,
                price=formatted,
                difference=Decimal(amount) - snapshot.amount,
            )
            if shop not in offers or offer.difference < offers[shop].difference:
                offers[shop] = offer
        return tuple(sorted(offers.values(), key=lambda o: (o.difference, o.shop)))


def store_shop_products(
    connection: sqlite3.Connection,
    feed_id: str,
    products: Iterable[ShopProduct],
) -> None:
    """Save product names and their model numbers inside the caller's transaction."""
    unique = {product.product_id: product for product in products}
    connection.executemany(
        "DELETE FROM shop_product_codes WHERE feed_id = ? AND product_id = ?",
        ((feed_id, product_id) for product_id in unique),
    )
    connection.executemany(
        "INSERT OR REPLACE INTO shop_products (feed_id, product_id, title, link) "
        "VALUES (?, ?, ?, ?)",
        (
            (feed_id, product.product_id, product.title, product.link)
            for product in unique.values()
        ),
    )
    connection.executemany(
        "INSERT INTO shop_product_codes (code, feed_id, product_id) VALUES (?, ?, ?)",
        (
            (code, feed_id, product.product_id)
            for product in unique.values()
            for code in product_codes(product.title)
        ),
    )


def prune_shop_products(connection: sqlite3.Connection) -> None:
    """Forget products whose price is no longer tracked."""
    for table in ("shop_product_codes", "shop_products"):
        connection.execute(
            f"DELETE FROM {table} WHERE NOT EXISTS ("  # noqa: S608
            "SELECT 1 FROM price_snapshots AS snapshot "
            f"WHERE snapshot.feed_id = {table}.feed_id "
            f"AND snapshot.product_id = {table}.product_id)",
        )


def _shop_name(link: str) -> str | None:
    hostname = urlsplit(link).hostname
    return None if hostname is None else hostname.removeprefix("www.")


def _is_comparable(amount: Decimal, other: Decimal) -> bool:
    return 0 < max(amount, other) <= min(amount, other) * MAX_PRICE_RATIO
