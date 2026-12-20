"""Validated Shopify storefront products and their priced variants."""

import re
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from typing import Annotated, ClassVar, Final
from urllib.parse import quote, unquote, urlsplit

from pydantic import BaseModel, ConfigDict, Field, JsonValue, field_validator

from rss2discord.price_amount import canonicalize_price_amount
from rss2discord.providers.shopify.bounds import (
    MAX_SHOPIFY_VARIANTS_PER_PRODUCT,
    SHOPIFY_CDN_HOST,
    ShopifyStore,
)
from rss2discord.providers.text_normalization import require_display_text

DEFAULT_VARIANT_TITLE: Final = "Default Title"
_PRICE_PATTERN: Final = r"^\d{1,12}(?:\.\d{1,4})?$"
_HANDLE_RE: Final = re.compile(r"[\w-]{1,255}")


class RawShopifyVariant(BaseModel):
    model_config: ClassVar[ConfigDict] = ConfigDict(extra="ignore", frozen=True)

    id: Annotated[int, Field(gt=0)]
    title: Annotated[str, Field(max_length=512)] = ""
    price: Annotated[str, Field(pattern=_PRICE_PATTERN)]
    compare_at_price: Annotated[str, Field(pattern=_PRICE_PATTERN)] | None = None
    available: bool = False
    sku: Annotated[str, Field(max_length=128)] | None = None

    @field_validator("compare_at_price", mode="before")
    @classmethod
    def blank_compare_at_price(cls, value: JsonValue) -> JsonValue:
        # Some stores send "" rather than null when there is no sale price.
        return None if value == "" else value


class RawShopifyImage(BaseModel):
    model_config: ClassVar[ConfigDict] = ConfigDict(extra="ignore", frozen=True)

    src: Annotated[str, Field(max_length=2_048)] = ""


class RawShopifyProduct(BaseModel):
    """The subset of one ``products.json`` product that cards need."""

    model_config: ClassVar[ConfigDict] = ConfigDict(extra="ignore", frozen=True)

    id: Annotated[int, Field(gt=0)]
    title: Annotated[str, Field(min_length=1, max_length=512)]
    handle: Annotated[str, Field(min_length=1, max_length=255)]
    published_at: datetime | None = None
    vendor: Annotated[str, Field(max_length=256)] | None = None
    product_type: Annotated[str, Field(max_length=256)] | None = None
    variants: Annotated[
        tuple[RawShopifyVariant, ...],
        Field(min_length=1, max_length=MAX_SHOPIFY_VARIANTS_PER_PRODUCT),
    ]
    images: tuple[RawShopifyImage, ...] = ()

    @field_validator("images", mode="before")
    @classmethod
    def keep_first_image(cls, images: JsonValue) -> JsonValue:
        # Only the first image is used; a long gallery must not fail the page.
        return images[:1] if isinstance(images, list) else images

    @field_validator("title")
    @classmethod
    def normalize_title(cls, title: str) -> str:
        return require_display_text(title)


@dataclass(frozen=True, slots=True)
class ShopifyVariant:
    variant_id: str
    title: str | None
    price: Decimal
    compare_at_price: Decimal | None
    available: bool
    sku: str | None


@dataclass(frozen=True, slots=True)
class ShopifyProduct:
    product_id: str
    title: str
    url: str
    image_url: str | None
    vendor: str | None
    product_type: str | None
    published_at: datetime | None
    currency: str
    variants: tuple[ShopifyVariant, ...]

    @property
    def priced_variants(self) -> tuple[ShopifyVariant, ...]:
        return tuple(variant for variant in self.variants if variant.price > 0)


@dataclass(frozen=True, slots=True)
class ShopifyOffer:
    """One priced variant, the unit of price and restock monitoring."""

    product: ShopifyProduct
    variant: ShopifyVariant

    @property
    def title(self) -> str:
        if self.variant.title is None:
            return self.product.title
        return f"{self.product.title} - {self.variant.title}"

    @property
    def url(self) -> str:
        if len(self.product.variants) == 1:
            return self.product.url
        return f"{self.product.url}?variant={self.variant.variant_id}"


def build_product(
    raw: RawShopifyProduct,
    store: ShopifyStore,
    currency: str,
) -> ShopifyProduct | None:
    """Return a product, or None when its link or prices are unusable."""
    if _HANDLE_RE.fullmatch(raw.handle) is None:
        return None
    variants: list[ShopifyVariant] = []
    for variant in raw.variants:
        built = _build_variant(variant)
        if built is None:
            return None
        variants.append(built)
    return ShopifyProduct(
        product_id=str(raw.id),
        title=raw.title,
        url=f"{store.origin}/products/{quote(raw.handle, safe='')}",
        image_url=_first_image_url(raw.images, store.hostname),
        vendor=_optional_text(raw.vendor),
        product_type=_optional_text(raw.product_type),
        published_at=raw.published_at,
        currency=currency,
        variants=tuple(variants),
    )


def _first_image_url(
    images: tuple[RawShopifyImage, ...],
    hostname: str,
) -> str | None:
    for image in images:
        url = first_party_image_url(image.src, hostname)
        if url is not None:
            return url
    return None


def first_party_image_url(url: str, hostname: str) -> str | None:
    """Accept only Shopify's CDN or the store's own ``/cdn/shop/`` path."""
    try:
        parsed = urlsplit(url)
        port = parsed.port
    except ValueError:
        return None
    path = unquote(parsed.path)
    allowed = (
        parsed.hostname == SHOPIFY_CDN_HOST and path.startswith("/s/files/")
    ) or (parsed.hostname == hostname and path.startswith("/cdn/shop/"))
    if (
        not allowed
        or parsed.scheme != "https"
        or port not in {None, 443}
        or parsed.username is not None
        or parsed.password is not None
        or parsed.fragment
        or "\\" in path
        or any(segment in {".", ".."} for segment in path.split("/"))
    ):
        return None
    return url


def _build_variant(raw: RawShopifyVariant) -> ShopifyVariant | None:
    price = Decimal(raw.price)
    compare_at = Decimal(raw.compare_at_price) if raw.compare_at_price else None
    try:
        canonicalize_price_amount(price)
        if compare_at is not None:
            canonicalize_price_amount(compare_at)
    except ValueError:
        return None
    title = _optional_text(raw.title)
    return ShopifyVariant(
        variant_id=str(raw.id),
        title=None if title == DEFAULT_VARIANT_TITLE else title,
        price=price,
        compare_at_price=compare_at if compare_at and compare_at > price else None,
        available=raw.available,
        sku=_optional_text(raw.sku),
    )


def _optional_text(value: str | None) -> str | None:
    if value is None:
        return None
    try:
        return require_display_text(value)
    except ValueError:
        return None
