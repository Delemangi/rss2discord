"""Discord Components V2 identifiers, limits and shared card tokens."""

import re
from typing import Final

type JSONValue = (
    bool | int | float | str | list[JSONValue] | dict[str, JSONValue] | None
)

DEFAULT_ACCENT_COLOR: Final = 5814783
# A price move states its own direction through the accent bar, so the reader
# can tell a drop from a rise before parsing any numbers. Read from the buyer's
# side: cheaper is good news.
PRICE_DECREASE_ACCENT_COLOR: Final = 0x3BA55D
PRICE_INCREASE_ACCENT_COLOR: Final = 0xED4245
IS_COMPONENTS_V2: Final = 1 << 15
TEXT_DISPLAY_COMPONENT: Final = 10
SECTION_COMPONENT: Final = 9
THUMBNAIL_COMPONENT: Final = 11
MEDIA_GALLERY_COMPONENT: Final = 12
SEPARATOR_COMPONENT: Final = 14
CONTAINER_COMPONENT: Final = 17
ACTION_ROW_COMPONENT: Final = 1
BUTTON_COMPONENT: Final = 2
LINK_BUTTON_STYLE: Final = 5
MAX_BUTTON_URL_CHARACTERS: Final = 512
MAX_BUTTON_LABEL_CHARACTERS: Final = 80
DISCUSSION_LABEL: Final = "Discussion"
DISCUSSION_EMOJI: Final = "\N{SPEECH BALLOON}"
NON_ALPHANUMERIC: Final[re.Pattern[str]] = re.compile(r"[\W_]+")

# Discord counts every Text Display in the message against one shared budget.
MAX_TEXT_DISPLAY_CHARACTERS: Final = 4000
MAX_THUMBNAIL_DESCRIPTION_CHARACTERS: Final = 1024
# A shorter title, such as "v1" or "Sale", may open a description by chance.
MIN_REPEATED_TITLE_CHARACTERS: Final = 12

# Per-block ceilings. They sum to well under the shared budget so the
# description always keeps a usable share no matter how hostile an entry is.
MAX_HEADING_CHARACTERS: Final = 1024
MAX_HEADING_TITLE_CHARACTERS: Final = 300
MAX_METRICS_CHARACTERS: Final = 512
MAX_FOOTER_LINE_CHARACTERS: Final = 512
MAX_METRIC_LABEL_CHARACTERS: Final = 48
MAX_METRIC_VALUE_CHARACTERS: Final = 64
# Keep free-text bodies scannable; the linked source carries the full text.
MAX_DESCRIPTION_CHARACTERS: Final = 600
# A hard input bound protects the renderer. Grouping keeps the visible output
# to a few lines, so this sits above the densest producer metrics while still
# stopping hostile or malformed lists.
MAX_RENDERED_METRICS: Final = 16
MAX_MEDIA_GALLERY_ITEMS: Final = 10
# A well-formed <t:...:R> is tiny; this only bounds unparseable timestamps,
# which fall back to being echoed verbatim.
MAX_FOOTER_TIMESTAMP_CHARACTERS: Final = 128
# Brief stock flickers are not worth a card line; only a real outage is.
MIN_RESTOCK_OUTAGE_SECONDS: Final = 86_400

SEPARATOR_SPACING_COMPACT: Final = 1
METADATA_SEPARATOR: Final = " • "
HEADLINE_BADGE_SEPARATOR: Final = " · "
SUBTEXT_PREFIX: Final = "-# "
# Always written as an escape, so the character stays visible to whoever edits
# this. It splits a bare link's scheme to stop Discord auto-linking it, and it
# fills the blank line below.
ZERO_WIDTH_SPACE: Final = "\u200b"
# A Separator component cannot sit inside a Section, and its smallest spacing is
# several lines tall regardless, so the gap above the supporting metrics is a
# blank subtext line instead: subtext line height keeps it to roughly one line.
METRICS_GAP: Final = f"{SUBTEXT_PREFIX}{ZERO_WIDTH_SPACE}"
ELLIPSIS: Final = "…"
UNTITLED_ENTRY: Final = "No Title"
ATTACHMENT_FILENAMES: Final = frozenset(
    {
        "product-image.gif",
        "product-image.jpg",
        "product-image.png",
        "product-image.webp",
    },
)
BARE_LINK_PREFIX: Final[re.Pattern[str]] = re.compile(
    r"\b(?:https?://|www\.)",
    re.IGNORECASE,
)
LINE_BREAK: Final[re.Pattern[str]] = re.compile("[\r\n\v\f\u2028\u2029]+")
TIMESTAMP_TOKEN: Final[re.Pattern[str]] = re.compile(r"<t:\d+:[RrFfTtDd]>")
