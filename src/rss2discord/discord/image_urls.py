from collections.abc import Mapping
from typing import Final, Literal
from urllib.parse import quote, unquote, urlsplit, urlunsplit

WORDPRESS_IMAGE_PATH_PREFIXES: Final = ("/wp-content/uploads/",)
ANANAS_IMAGE_HOST: Final = "static.ananas.rs"
ANANAS_IMAGE_PATH_PREFIXES: Final = ("/assets/",)
ANHOCH_IMAGE_HOST: Final = "www.anhoch.com"
ANHOCH_IMAGE_PATH_PREFIXES: Final = ("/images/", "/storage/media/")
DDSTORE_IMAGE_HOST: Final = "ddstore.mk"
DDSTORE_IMAGE_PATH_PREFIXES: Final = ("/media/",)
GALERIJA_IMAGE_HOST: Final = "galerija.com.mk"
GALERIJA_IMAGE_PATH_PREFIXES: Final = WORDPRESS_IMAGE_PATH_PREFIXES
ITMK_FORUM_IMAGE_HOST: Final = "forum.it.mk"
ITMK_FORUM_IMAGE_PATH_PREFIXES: Final = ("/data/attachments/",)
JOBS_COM_MK_IMAGE_HOST: Final = "jobs.com.mk"
JOBS_COM_MK_IMAGE_PATH_PREFIXES: Final = WORDPRESS_IMAGE_PATH_PREFIXES
LAPTOP_MK_IMAGE_HOST: Final = "laptop.mk"
LAPTOP_MK_IMAGE_PATH_PREFIXES: Final = ("/image/",)
SMARTSHOP_IMAGE_HOST: Final = "smartshop.mk"
SMARTSHOP_IMAGE_PATH_PREFIXES: Final = WORDPRESS_IMAGE_PATH_PREFIXES
# These hosts refuse both Discord and rss2discord, so a card shows no picture
# rather than an empty box.
UNAVAILABLE_IMAGE_HOSTS: Final = frozenset({"all4net.mk"})
type ImageSource = Literal[
    "ananas",
    "anhoch",
    "ddstore",
    "galerija",
    "itmk_forum",
    "jobs_com_mk",
    "laptop_mk",
    "smartshop",
]
IMAGE_POLICY_BY_SOURCE: Final[Mapping[ImageSource, tuple[str, tuple[str, ...]]]] = {
    "ananas": (ANANAS_IMAGE_HOST, ANANAS_IMAGE_PATH_PREFIXES),
    "anhoch": (ANHOCH_IMAGE_HOST, ANHOCH_IMAGE_PATH_PREFIXES),
    "ddstore": (DDSTORE_IMAGE_HOST, DDSTORE_IMAGE_PATH_PREFIXES),
    "galerija": (GALERIJA_IMAGE_HOST, GALERIJA_IMAGE_PATH_PREFIXES),
    "itmk_forum": (ITMK_FORUM_IMAGE_HOST, ITMK_FORUM_IMAGE_PATH_PREFIXES),
    "jobs_com_mk": (JOBS_COM_MK_IMAGE_HOST, JOBS_COM_MK_IMAGE_PATH_PREFIXES),
    "laptop_mk": (LAPTOP_MK_IMAGE_HOST, LAPTOP_MK_IMAGE_PATH_PREFIXES),
    "smartshop": (SMARTSHOP_IMAGE_HOST, SMARTSHOP_IMAGE_PATH_PREFIXES),
}
IMAGE_SOURCE_BY_STRATEGY: Final[Mapping[str, ImageSource]] = {
    "ananas": "ananas",
    "anhoch": "anhoch",
    "ddstore": "ddstore",
    "itmk_oglasnik": "itmk_forum",
    "laptop_mk": "laptop_mk",
}
# Sites on a shared strategy whose images Discord cannot fetch for itself:
# their hosts refuse Discord's image proxy, which left an empty image box.
IMAGE_SOURCE_BY_SHOP_HOST: Final[Mapping[tuple[str, str], ImageSource]] = {
    ("rss", JOBS_COM_MK_IMAGE_HOST): "jobs_com_mk",
    ("woocommerce", GALERIJA_IMAGE_HOST): "galerija",
    ("woocommerce", SMARTSHOP_IMAGE_HOST): "smartshop",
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


def is_unavailable_image(url: str) -> bool:
    """Report whether the picture's host is known to refuse every request."""
    try:
        hostname = urlsplit(url).hostname
    except ValueError:
        return False
    return (hostname or "").removeprefix("www.") in UNAVAILABLE_IMAGE_HOSTS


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
