from collections.abc import Mapping
from typing import Final, Literal
from urllib.parse import quote, unquote, urlsplit, urlunsplit

ANANAS_IMAGE_HOST: Final = "static.ananas.rs"
ANANAS_IMAGE_PATH_PREFIXES: Final = ("/assets/",)
ANHOCH_IMAGE_HOST: Final = "www.anhoch.com"
ANHOCH_IMAGE_PATH_PREFIXES: Final = ("/images/", "/storage/media/")
DDSTORE_IMAGE_HOST: Final = "ddstore.mk"
DDSTORE_IMAGE_PATH_PREFIXES: Final = ("/media/",)
GALERIJA_IMAGE_HOST: Final = "galerija.com.mk"
GALERIJA_IMAGE_PATH_PREFIXES: Final = ("/wp-content/uploads/",)
ITMK_FORUM_IMAGE_HOST: Final = "forum.it.mk"
ITMK_FORUM_IMAGE_PATH_PREFIXES: Final = ("/data/attachments/",)
type ImageSource = Literal["ananas", "anhoch", "ddstore", "galerija", "itmk_forum"]
IMAGE_POLICY_BY_SOURCE: Final[Mapping[ImageSource, tuple[str, tuple[str, ...]]]] = {
    "ananas": (ANANAS_IMAGE_HOST, ANANAS_IMAGE_PATH_PREFIXES),
    "anhoch": (ANHOCH_IMAGE_HOST, ANHOCH_IMAGE_PATH_PREFIXES),
    "ddstore": (DDSTORE_IMAGE_HOST, DDSTORE_IMAGE_PATH_PREFIXES),
    "galerija": (GALERIJA_IMAGE_HOST, GALERIJA_IMAGE_PATH_PREFIXES),
    "itmk_forum": (ITMK_FORUM_IMAGE_HOST, ITMK_FORUM_IMAGE_PATH_PREFIXES),
}
IMAGE_SOURCE_BY_STRATEGY: Final[Mapping[str, ImageSource]] = {
    "ananas": "ananas",
    "anhoch": "anhoch",
    "ddstore": "ddstore",
    "itmk_oglasnik": "itmk_forum",
}
# Shops on a shared strategy whose images Discord cannot fetch for itself:
# their hosts refuse Discord's image proxy, which left an empty image box.
IMAGE_SOURCE_BY_SHOP_HOST: Final[Mapping[tuple[str, str], ImageSource]] = {
    ("woocommerce", GALERIJA_IMAGE_HOST): "galerija",
}


def image_source_for(strategy: str, feed_url: str) -> ImageSource | None:
    """Return the image source whose thumbnails rss2discord uploads itself."""
    source = IMAGE_SOURCE_BY_STRATEGY.get(strategy)
    if source is not None:
        return source
    try:
        hostname = urlsplit(feed_url).hostname
    except ValueError:
        return None
    if hostname is None:
        return None
    return IMAGE_SOURCE_BY_SHOP_HOST.get((strategy, hostname.removeprefix("www.")))


def canonical_product_image_url(url: str, source: ImageSource) -> str | None:
    """Return a canonical URL only for an approved first-party image path."""
    try:
        parsed = urlsplit(url)
        port = parsed.port
    except ValueError:
        return None
    hostname, path_prefixes = IMAGE_POLICY_BY_SOURCE[source]
    if (
        parsed.scheme != "https"
        or parsed.hostname != hostname
        or parsed.username is not None
        or parsed.password is not None
        or port not in {None, 443}
        or parsed.fragment
    ):
        return None
    decoded_path = unquote(parsed.path)
    if (
        "\\" in parsed.path
        or "\\" in decoded_path
        or decoded_path.count("/") != parsed.path.count("/")
        or any(segment in {".", ".."} for segment in decoded_path.split("/"))
        or not decoded_path.startswith(path_prefixes)
    ):
        return None
    canonical_path = quote(decoded_path, safe="/-._~")
    return urlunsplit(("https", hostname, canonical_path, parsed.query, ""))
