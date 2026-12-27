"""Render the same product's price in other shops as one line."""

from typing import Final

from rss2discord.models import ShopOffer

from .card_text import escape_metadata_text, safe_markdown_url
from .price_text import tidy_prices

MAX_LISTED_SHOPS: Final = 3


def build_shop_comparison(offers: tuple[ShopOffer, ...]) -> str | None:
    """Say where the product is cheaper, or that this shop has the best price."""
    if not offers:
        return None
    cheaper = [offer for offer in offers if offer.difference < 0]
    if cheaper:
        return f"**Cheaper elsewhere:** {_shop_list(cheaper)}"
    same = [offer for offer in offers if offer.difference == 0]
    if same:
        return f"**Same price:** {_shop_list(same, with_price=False)}"
    return f"**Cheapest of {len(offers) + 1} shops** · next {_shop_list(offers[:1])}"


def _shop_list(
    offers: list[ShopOffer] | tuple[ShopOffer, ...],
    *,
    with_price: bool = True,
) -> str:
    return " · ".join(
        f"{_shop_link(offer)} {escape_metadata_text(tidy_prices(offer.price))}"
        if with_price
        else _shop_link(offer)
        for offer in offers[:MAX_LISTED_SHOPS]
    )


def _shop_link(offer: ShopOffer) -> str:
    link = safe_markdown_url(offer.link)
    return offer.shop if link is None else f"[{offer.shop}]({link})"
