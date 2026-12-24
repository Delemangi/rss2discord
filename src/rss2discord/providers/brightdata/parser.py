"""Convert Reddit's own listing markup to the listing models."""

from datetime import datetime
from html import escape
from typing import Final
from urllib.parse import urljoin

from bs4 import BeautifulSoup, Tag

from rss2discord.providers.reddit.bounds import REDDIT_DISCUSSION_ORIGIN
from rss2discord.providers.reddit.models import (
    RedditGalleryData,
    RedditGalleryItem,
    RedditMedia,
    RedditMediaSource,
    RedditPost,
)

_BODY_BLOCKS: Final = ("p", "li", "pre", "h1", "h2", "h3", "h4", "h5", "h6")


def parse_reddit_listing(page: str, subreddit: str) -> tuple[RedditPost, ...]:
    """Return the subreddit's posts in page order, without promoted ones."""
    soup = BeautifulSoup(page, "html.parser")
    posts: list[RedditPost] = []
    for card in soup.find_all("shreddit-post"):
        if _attribute(card, "subreddit-name").casefold() != subreddit.casefold():
            continue
        post = _parse_card(card)
        if post is not None:
            posts.append(post)
    return tuple(posts)


def _parse_card(card: Tag) -> RedditPost | None:
    name = _attribute(card, "id")
    title = _attribute(card, "post-title")
    permalink = _attribute(card, "permalink")
    created_utc = _timestamp(_attribute(card, "created-timestamp"))
    if (
        not name.startswith("t3_")
        or not title
        or not permalink.startswith("/r/")
        or created_utc is None
    ):
        return None
    post = RedditPost(
        name=name,
        id=name.removeprefix("t3_"),
        title=title,
        author=_attribute(card, "author") or None,
        created_utc=created_utc,
        permalink=permalink,
        subreddit=_attribute(card, "subreddit-name"),
        link_flair_text=_flair(card),
        over_18=_is_marked(card, "nsfw"),
        spoiler=_is_marked(card, "spoiler"),
    )
    target = _attribute(card, "content-href")
    match _attribute(card, "post-type"):
        case "crosspost":
            post.is_self = True
            parent = _crosspost_parent(card, target)
            if parent is not None:
                post.crosspost_parent_list = [parent.model_dump()]
        case "text" | "gallery" | "image" as kind:
            _add_content(post, card, kind)
        case _:
            post.url = urljoin(REDDIT_DISCUSSION_ORIGIN, target)
            post.domain = _attribute(card, "domain") or None
    return post


def _crosspost_parent(card: Tag, target: str) -> RedditPost | None:
    """Rebuild the original post, whose content the crosspost card embeds."""
    segments = target.split("/")
    if len(segments) < 5 or segments[1] != "r" or segments[3] != "comments":
        return None
    parent = RedditPost(
        name=f"t3_{segments[4]}",
        id=segments[4],
        permalink=target,
        subreddit=segments[2],
    )
    if card.find("gallery-carousel") is not None:
        kind = "gallery"
    elif _primary_image(card) is not None:
        kind = "image"
    else:
        kind = "text"
    _add_content(parent, card, kind)
    return parent


def _add_content(post: RedditPost, card: Tag, kind: str) -> None:
    if kind == "text":
        post.is_self = True
        post.selftext = _body(card)
    elif kind == "image":
        post.post_hint = "image"
        post.url = _primary_image(card) or _attribute(card, "content-href")
    else:
        images = _gallery_images(card)
        post.is_gallery = True
        post.gallery_data = RedditGalleryData(
            items=[RedditGalleryItem(media_id=str(i)) for i in range(len(images))],
        )
        post.media_metadata = {
            str(i): RedditMedia(s=RedditMediaSource(u=image))
            for i, image in enumerate(images)
        }


def _body(card: Tag) -> str:
    content = card.select_one('[property="schema:articleBody"]')
    if content is None:
        return ""
    blocks = [
        " ".join(block.get_text().split())
        for block in content.find_all(_BODY_BLOCKS)
        # A list item's own paragraph would otherwise repeat its text.
        if block.find_parent(_BODY_BLOCKS) is None
    ]
    text = "\n\n".join(block for block in blocks if block)
    # The strategy strips tags from post bodies, so typed ones must be escaped.
    return escape(text, quote=False)


def _is_marked(card: Tag, reason: str) -> bool:
    blurred = f'shreddit-blurred-container[reason="{reason}"]'
    return card.has_attr(reason) or card.select_one(blurred) is not None


def _flair(card: Tag) -> str | None:
    flair = card.find("shreddit-post-flair")
    if flair is None:
        return None
    return " ".join(flair.get_text().split()) or None


def _primary_image(card: Tag) -> str | None:
    """Return the full-size image, or the resized one shown on the card."""
    for selector in ("zoomable-img img", "img[data-post-media-primary]"):
        image = card.select_one(selector)
        source = _image_source(image) if image is not None else ""
        if source:
            return source
    return None


def _gallery_images(card: Tag) -> list[str]:
    images: list[str] = []
    for page in card.select('gallery-carousel li[slot^="page-"]'):
        sources = [
            source for image in page.find_all("img") if (source := _image_source(image))
        ]
        if sources:
            # The last image of each page is the full-size one.
            images.append(sources[-1])
    return images


def _image_source(image: Tag) -> str:
    # Images outside the first screen keep their address in a lazy attribute.
    return _attribute(image, "src") or _attribute(image, "data-lazy-src")


def _attribute(tag: Tag, name: str) -> str:
    value = tag.get(name)
    return value.strip() if isinstance(value, str) else ""


def _timestamp(value: str) -> float | None:
    try:
        return datetime.fromisoformat(value).timestamp()
    except ValueError:
        return None
