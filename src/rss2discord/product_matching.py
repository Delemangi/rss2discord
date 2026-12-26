"""Recognise the same product in several shops by its model number."""

import re
from decimal import Decimal
from typing import Final

MIN_CODE_CHARACTERS: Final = 6
# A part number this long also settles the memory and storage of a laptop or
# phone; a shorter one names a model sold in several configurations.
FULL_PART_NUMBER_CHARACTERS: Final = 10
_CODE: Final = re.compile(r"[a-z0-9][a-z0-9\-/.+]*[a-z0-9]")
# "Toner for HP M201" names what it fits, not what it is.
_FITS: Final = re.compile(r"(?i:\b(?:for|за|për|compatible with))\s+(?=[A-Z])")
# Specifications that look like model numbers but are shared by many products.
_SPECIFICATION: Final = re.compile(
    r"\d+(?:[.,]\d+)?(?:[kmgt]?b|[kmg]?hz|[kmg]?bps|[km]?wh?|m?ah|k?va?|[mck]?m"
    r"|m?l|k?g|ms|k|p|bit|in|inch|dpi|rpm|btu|nits?|db|ports?|pin|lm|pa|core|hz.*)"
    r"|\d+x\d*.*|\d+-?in-?\d+|\d+-\d+[a-z]{1,3}|80-?plus.*"
    r"|(?:ddr|gddr|lpddr|usb|type-?c|ip|ipx|cat|rj|wi-?fi|802|pcie?|sata|sas|m\.?2"
    r"|nvme|cl|wpa|win|windows|android|hdr|hdmi|dp|displayport|bluetooth|bt|gen|lga"
    r"|am|rtx|gtx|rx|iphone|ipad|galaxy|core|ultra|ryzen|i[3579]|gigabit|qi)"
    r"-?\d.*"
    # Wi-Fi speed classes, memory pairs, wavelengths, and transfer speeds.
    r"|(?:ax|ac|be|n)\d{3,5}|\d+gb.*|\d+(?:mts|mbs|nm|base\w*)"
    # Families and laptop bodies: "Evolve2", "15AHP10".
    r"|[a-z]{4,}\d|1\d[a-z]{3}\d{1,2}"
    # Consoles that an accessory works with: "PS3/PS4/PS5/PC".
    r"|.*ps[345].*"
    # Processors name every laptop and computer built with them.
    r"|\d{3,5}(?:h|hx|hs|u|k|kf|ks|f|x|xt|x3d|g|gt|ge|v|hk|t)",
)
_VARIANT_WORDS: Final = frozenset(
    [
        "d4",
        "d5",
        "ii",
        "iii",
        "iv",
        "lite",
        "max",
        "mini",
        "plus",
        "pro",
        "ultra",
        "v2",
        "v3",
        "v4",
        "wifi",
    ],
)
# Compatible ink and toner carry the original's code and even its brand.
_CONSUMABLE: Final = re.compile(
    r"\b(?:toner|ink|cartridge|тонер|мастило|патрон|картриџ|кертриџ|боја за)",
    re.IGNORECASE,
)
_CAPACITY: Final = re.compile(r"(?:(\d{1,2})\s*[xх]\s*)?(\d{1,4})\s*([gt])b\b")
# Whole words only: the "CR" of a "CR2450" battery is not a brand.
_NAME: Final = re.compile(r"(?<![\w-])[a-z]{2,}(?![\w-]*\d)")
# Latin words that name a kind of product or a feature rather than a brand.
_COMMON_WORDS: Final = frozenset(
    {
        "adapter",
        "and",
        "argb",
        "black",
        "blue",
        "bluetooth",
        "cable",
        "card",
        "cartridge",
        "case",
        "cooler",
        "cooling",
        "cpu",
        "dpi",
        "fan",
        "for",
        "full",
        "gaming",
        "gb",
        "gen",
        "hd",
        "headphones",
        "headset",
        "ink",
        "ips",
        "keyboard",
        "laptop",
        "laser",
        "laserjet",
        "led",
        "max",
        "mini",
        "monitor",
        "mouse",
        "pc",
        "printer",
        "pro",
        "qled",
        "red",
        "rgb",
        "router",
        "smart",
        "speaker",
        "ssd",
        "steering",
        "switch",
        "tb",
        "toner",
        "tv",
        "uhd",
        "usb",
        "wheel",
        "white",
        "wifi",
        "wired",
        "wireless",
        "with",
    },
)


def product_codes(title: str) -> frozenset[str]:
    """Return the model numbers in a product name, without punctuation."""
    return frozenset(_code_positions(title))


def is_same_product(title: str, other: str) -> bool:
    """Report whether two shops' names describe one product.

    A shared model number is not enough: a compatible toner carries the code of
    the original, and "A520M-PLUS" and "A520M-PLUS II" are different boards. So
    the names must also share a brand and agree on the variant and capacity.
    """
    if _CONSUMABLE.search(title) or _CONSUMABLE.search(other):
        return False
    if ("outlet" in title.lower()) != ("outlet" in other.lower()):
        return False
    codes, other_codes = _code_positions(title), _code_positions(other)
    shared = codes.keys() & other_codes.keys()
    same_variant = [
        code
        for code in shared
        if _variant(title, codes[code]) == _variant(other, other_codes[code])
    ]
    if not same_variant:
        return False
    capacities, other_capacities = _capacities(title), _capacities(other)
    if not (capacities <= other_capacities or other_capacities <= capacities):
        return False
    if (
        bool(capacities) != bool(other_capacities)
        and max(map(len, same_variant)) < FULL_PART_NUMBER_CHARACTERS
    ):
        return False
    return not _names(title).isdisjoint(_names(other))


def _code_positions(title: str) -> dict[str, int]:
    """Map each model number to the position where it ends in the name."""
    fits = _FITS.search(title)
    text = (title if fits is None else title[: fits.start()]).lower()
    found: dict[str, int] = {}
    for match in _CODE.finditer(text):
        word = match[0]
        code = re.sub(r"[^a-z0-9]", "", word)
        if (
            len(code) >= MIN_CODE_CHARACTERS
            and any(char.isdigit() for char in code)
            and any(char.isalpha() for char in code)
            and _SPECIFICATION.fullmatch(word) is None
            and _SPECIFICATION.fullmatch(code) is None
        ):
            found.setdefault(code, match.end())
    return found


def _variant(title: str, position: int) -> frozenset[str]:
    """Return variant words such as "Pro" that directly follow a model number."""
    following = re.split(r"[^\w\s-]|\s[-–—]\s", title[position:].lower())[0]
    return _VARIANT_WORDS & set(following.replace("wi-fi", "wifi").split()[:2])


def _capacities(title: str) -> frozenset[Decimal]:
    found: set[Decimal] = set()
    for count, size, unit in _CAPACITY.findall(title.lower()):
        capacity = Decimal(size) * (1000 if unit == "t" else 1)
        found |= {capacity, capacity * int(count or 1)}
    return frozenset(found)


def _names(title: str) -> frozenset[str]:
    fits = _FITS.search(title)
    text = (title if fits is None else title[: fits.start()]).lower()
    return frozenset(_NAME.findall(text)) - _COMMON_WORDS
