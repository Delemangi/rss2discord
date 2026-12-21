"""Validated WooCommerce Store API models shared by every shop."""

import re
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from typing import Annotated, ClassVar, Final, Self
from urllib.parse import urlsplit

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    JsonValue,
    field_validator,
    model_validator,
)

from rss2discord.price_amount import canonicalize_price_amount
from rss2discord.providers.text_normalization import require_display_text

MAX_WOOCOMMERCE_CATEGORIES_PER_PRODUCT: Final = 16
MAX_WOOCOMMERCE_IMAGES_PER_PRODUCT: Final = 24


class WooCommercePrices(BaseModel):
    model_config: ClassVar[ConfigDict] = ConfigDict(extra="ignore", frozen=True)

    price: Annotated[str, Field(pattern=r"^\d+$", max_length=24)]
    regular_price: Annotated[str, Field(pattern=r"^\d*$", max_length=24)] = ""
    currency_code: Annotated[str, Field(pattern=r"^[A-Z]{3}$")]
    currency_minor_unit: Annotated[int, Field(ge=0, le=4)]

    @model_validator(mode="after")
    def require_persistable_prices(self) -> Self:
        current = self.current_amount
        regular = self.regular_amount
        canonicalize_price_amount(current)
        canonicalize_price_amount(regular)
        if regular < current:
            msg = "regular price cannot be lower than current price"
            raise ValueError(msg)
        return self

    @property
    def current_amount(self) -> Decimal:
        return Decimal(self.price).scaleb(-self.currency_minor_unit)

    @property
    def regular_amount(self) -> Decimal:
        if not self.regular_price:
            return self.current_amount
        return Decimal(self.regular_price).scaleb(-self.currency_minor_unit)


class WooCommerceImage(BaseModel):
    model_config: ClassVar[ConfigDict] = ConfigDict(extra="ignore", frozen=True)

    src: Annotated[str, Field(max_length=2_048)] = ""
    thumbnail: Annotated[str, Field(max_length=2_048)] = ""


class WooCommerceCategory(BaseModel):
    model_config: ClassVar[ConfigDict] = ConfigDict(extra="ignore", frozen=True)

    id: Annotated[int, Field(gt=0)]
    name: Annotated[str, Field(min_length=1, max_length=256)]
    slug: Annotated[str, Field(max_length=256)] = ""

    @field_validator("name")
    @classmethod
    def normalize_name(cls, name: str) -> str:
        return require_display_text(name)


class WooCommerceProduct(BaseModel):
    """Validated subset of one WooCommerce Store API product."""

    model_config: ClassVar[ConfigDict] = ConfigDict(extra="ignore", frozen=True)

    id: Annotated[int, Field(gt=0)]
    name: Annotated[str, Field(min_length=1, max_length=512)]
    permalink: Annotated[str, Field(min_length=1, max_length=2_048)]
    sku: Annotated[str, Field(max_length=128)] = ""
    prices: WooCommercePrices
    images: Annotated[
        tuple[WooCommerceImage, ...],
        Field(max_length=MAX_WOOCOMMERCE_IMAGES_PER_PRODUCT),
    ] = ()
    categories: Annotated[
        tuple[WooCommerceCategory, ...],
        Field(max_length=MAX_WOOCOMMERCE_CATEGORIES_PER_PRODUCT),
    ] = ()
    is_in_stock: bool = False
    type: Annotated[str, Field(max_length=32)] = "simple"

    @field_validator("images", mode="before")
    @classmethod
    def normalize_images(cls, images: JsonValue) -> JsonValue:
        # PHP encodes an image array with non-sequential keys as an object.
        if isinstance(images, dict):
            images = list(images.values())
        # A shop may legitimately have more gallery images than a card needs.
        # Keep the bound without failing the whole catalog page for one product.
        if (
            isinstance(images, list)
            and len(images) > MAX_WOOCOMMERCE_IMAGES_PER_PRODUCT
        ):
            return images[:MAX_WOOCOMMERCE_IMAGES_PER_PRODUCT]
        return images

    @field_validator("categories", mode="before")
    @classmethod
    def require_bounded_categories(cls, categories: JsonValue) -> JsonValue:
        if (
            isinstance(categories, list)
            and len(categories) > MAX_WOOCOMMERCE_CATEGORIES_PER_PRODUCT
        ):
            msg = "too many product categories"
            raise ValueError(msg)
        return categories

    @field_validator("name")
    @classmethod
    def normalize_name(cls, name: str) -> str:
        return require_display_text(name)


@dataclass(frozen=True, slots=True)
class WooCommerceDiscoveryProduct:
    product: WooCommerceProduct
    published_at: datetime
    hostname: str


def first_party_product_url(url: str, hostname: str) -> str | None:
    """Return a product URL only when it stays on the configured shop.

    WooCommerce lets each shop choose its product permalink base, so the path
    cannot be assumed to start with ``/product/``. The host, scheme, port, and
    credential checks remain the security boundary.
    """
    if not _is_first_party_url(url, hostname, "/"):
        return None
    if urlsplit(url).path in {"", "/"}:
        return None
    return url


# WordPress may live in a subdirectory, e.g. /wp/wp-content/uploads/.
_UPLOADS_PATH_RE: Final = re.compile(r"(?:/[A-Za-z0-9_-]{1,64})?/wp-content/uploads/")


def first_party_image_url(
    product: WooCommerceProduct,
    hostname: str,
) -> str | None:
    """Return the first first-party uploaded image, preferring thumbnails."""
    for image in product.images:
        for candidate in (image.thumbnail, image.src):
            if candidate and _is_first_party_upload(candidate, hostname):
                return candidate
    return None


def _is_first_party_upload(url: str, hostname: str) -> bool:
    """Accept uploads at the site root or under one WordPress subdirectory."""
    if not _is_first_party_url(url, hostname, "/"):
        return False
    path = urlsplit(url).path
    return ".." not in path and _UPLOADS_PATH_RE.match(path) is not None


def _is_first_party_url(url: str, hostname: str, path_prefix: str) -> bool:
    try:
        parsed = urlsplit(url)
        port = 443 if parsed.port is None else parsed.port
    except ValueError:
        return False
    return (
        parsed.scheme == "https"
        and parsed.hostname == hostname
        and port == 443
        and parsed.username is None
        and parsed.password is None
        and parsed.path.startswith(path_prefix)
        and not parsed.fragment
    )
