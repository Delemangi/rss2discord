"""Validated Shopify storefront products and their priced variants."""

import re
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from typing import Annotated, ClassVar, Final
from urllib.parse import quote, unquote, urlsplit

from pydantic import (
    BaseModel,
    BeforeValidator,
    ConfigDict,
    Field,
    JsonValue,
    field_validator,
)
from pydantic.alias_generators import to_camel

from rss2discord.price_amount import canonicalize_price_amount
from rss2discord.providers.shopify.bounds import (
    SHOPIFY_CDN_HOST,
    SHOPIFY_PAGE_SIZE,
    SHOPIFY_VARIANTS_PER_PRODUCT,
    ShopifyStore,
)
from rss2discord.providers.text_normalization import require_display_text

DEFAULT_VARIANT_TITLE: Final = "Default Title"
_PRICE_PATTERN: Final = r"^\d{1,12}(?:\.\d{1,4})?$"
_HANDLE_RE: Final = re.compile(r"[\w-]{1,255}")


def _numeric_id(value: JsonValue) -> JsonValue:
    """Read the number out of an ID such as ``gid://shopify/Product/123``."""
    return value.rpartition("/")[2] if isinstance(value, str) else value


def _nodes(value: JsonValue) -> JsonValue:
    return value.get("nodes") if isinstance(value, dict) else value


def _amount(value: JsonValue) -> JsonValue:
    return value.get("amount") if isinstance(value, dict) else value


type _NumericId = Annotated[int, BeforeValidator(_numeric_id), Field(gt=0)]
type _Money = Annotated[str, BeforeValidator(_amount), Field(pattern=_PRICE_PATTERN)]


class _StorefrontModel(BaseModel):
    model_config: ClassVar[ConfigDict] = ConfigDict(
        extra="ignore",
        frozen=True,
        alias_generator=to_camel,
    )


class RawShopifyVariant(_StorefrontModel):
    id: _NumericId
    title: Annotated[str, Field(max_length=512)] = ""
    price: _Money
    compare_at_price: _Money | None = None
    available_for_sale: bool = False
    sku: Annotated[str, Field(max_length=128)] | None = None


class RawShopifyImage(_StorefrontModel):
    url: Annotated[str, Field(max_length=2_048)] = ""


class RawShopifyProduct(_StorefrontModel):
    """The subset of one Storefront API product that cards need."""

    id: _NumericId
    title: Annotated[str, Field(min_length=1, max_length=512)]
    handle: Annotated[str, Field(min_length=1, max_length=255)]
    published_at: datetime | None = None
    vendor: Annotated[str, Field(max_length=256)] | None = None
    product_type: Annotated[str, Field(max_length=256)] | None = None
    variants: Annotated[
        tuple[RawShopifyVariant, ...],
        BeforeValidator(_nodes),
        Field(min_length=1, max_length=SHOPIFY_VARIANTS_PER_PRODUCT),
    ]
    images: Annotated[tuple[RawShopifyImage, ...], BeforeValidator(_nodes)] = ()

    @field_validator("title")
    @classmethod
    def normalize_title(cls, title: str) -> str:
        return require_display_text(title)


class _PageInfo(_StorefrontModel):
    has_next_page: bool
    end_cursor: str | None = None


class StorefrontListing(_StorefrontModel):
    page_info: _PageInfo
    # Products are validated one by one, so a malformed one can be skipped.
    nodes: Annotated[list[JsonValue], Field(max_length=SHOPIFY_PAGE_SIZE)]

    @property
    def next_cursor(self) -> str | None:
        return self.page_info.end_cursor if self.page_info.has_next_page else None


class _Collection(_StorefrontModel):
    products: StorefrontListing


class _PaymentSettings(_StorefrontModel):
    currency_code: Annotated[str, Field(pattern=r"^[A-Z]{3}$")]


class _Shop(_StorefrontModel):
    payment_settings: _PaymentSettings


class _StorefrontData(_StorefrontModel):
    shop: _Shop
    products: StorefrontListing | None = None
    collection: _Collection | None = None

    @property
    def currency(self) -> str:
        return self.shop.payment_settings.currency_code

    def listing(self, *, collection: bool) -> StorefrontListing | None:
        if collection:
            return self.collection.products if self.collection else None
        return self.products


class _ErrorExtensions(_StorefrontModel):
    code: str | None = None


class _StorefrontError(_StorefrontModel):
    extensions: _ErrorExtensions = _ErrorExtensions()

    @property
    def code(self) -> str | None:
        return self.extensions.code


class StorefrontResponse(_StorefrontModel):
    data: _StorefrontData | None = None
    errors: tuple[_StorefrontError, ...] = ()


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
        url = first_party_image_url(image.url, hostname)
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
        available=raw.available_for_sale,
        sku=_optional_text(raw.sku),
    )


def _optional_text(value: str | None) -> str | None:
    if value is None:
        return None
    try:
        return require_display_text(value)
    except ValueError:
        return None
