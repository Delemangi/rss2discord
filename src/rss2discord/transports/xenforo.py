"""XenForo forum scraping strategy."""

import re
from collections.abc import Callable
from typing import Any, Final
from urllib.parse import urljoin, urlsplit, urlunsplit

import requests
from bs4 import BeautifulSoup
from forumscraper import Outputs, xenforo  # type: ignore[import-untyped]

from rss2discord.models import EntryData, EntryId
from rss2discord.transports.base import FeedFetchError, ScraperStrategy
from rss2discord.url_normalization import (
    normalize_http_url,
    normalize_remote_media_url,
)

# A quote is context for the reply, so only its opening is kept.
MAX_QUOTE_CHARACTERS: Final = 160
THREAD_PAGE_PATH: Final = re.compile(r"(?P<thread>.+/page-)(?P<number>\d{1,6})")
REQUEST_TIMEOUT_SECONDS: Final = 30
MARKDOWN_SPECIAL: Final = re.compile(r"([\\*_`~|>\[\]])")


class XenForoStrategy(ScraperStrategy):
    """Strategy for scraping XenForo forums."""

    def __init__(self) -> None:
        self._recorded_ids: set[str] = set()

    def restore_position(
        self,
        url: str,
        load_delivered_ids: Callable[[], set[str]],
    ) -> None:
        self._recorded_ids = load_delivered_ids()

    def fetch_entries(self, url: str) -> tuple[list[Any], str]:
        """Fetch the newest posts from a XenForo forum thread.

        The newest page may have started since the last scan. The page before it
        can then hold posts that no scan has seen, so it is read as well.
        """
        posts, title = self._fetch_page(url)
        if (
            posts
            and self._recorded_ids
            and self.get_entry_id(posts[0]) not in self._recorded_ids
            and (previous_url := _previous_page_url(url)) is not None
        ):
            earlier_posts, _ = self._fetch_page(previous_url)
            posts = [*earlier_posts, *posts]
        return posts, title

    def _fetch_page(self, url: str) -> tuple[list[Any], str]:
        try:
            scraper = xenforo(
                output=Outputs.data,
                thread_pages_max=1,
                requests={
                    "allow_redirects": True,
                },
            )
            result = scraper.get_thread(url)
        except Exception as error:
            raise FeedFetchError("XenForo", type(error).__name__) from None

        if not result or not isinstance(result, dict):
            raise FeedFetchError("XenForo", "EmptyResponse")

        threads = result.get("data", {}).get("threads", [])
        thread = threads[0] if threads else {}

        title = thread.get("title", "XenForo Thread")
        raw_thread_url = thread.get("url")
        thread_url = (
            normalize_http_url(str(raw_thread_url))
            if raw_thread_url is not None
            else None
        ) or normalize_http_url(url)
        posts = thread.get("posts", [])

        if not posts:
            return posts, title
        for post in posts:
            if isinstance(post, dict):
                post["title"] = title
                if thread_url:
                    post["thread_url"] = thread_url

        return posts, title

    def get_entry_id(self, entry: Any) -> EntryId | None:  # noqa: ANN401
        """Get unique identifier for a forum post."""
        if isinstance(entry, dict):
            raw_id = entry.get("id")
            if raw_id is not None:
                entry_id = str(raw_id).strip()
                if entry_id:
                    return EntryId(entry_id)
        return None

    def get_entry_data(self, entry: Any) -> EntryData:  # noqa: ANN401
        """Extract data from a forum post."""
        if not isinstance(entry, dict):
            entry = {"content": str(entry)}

        author = entry.get("author", entry.get("user", "Unknown"))
        title = entry.get("title", "XenForo Thread")

        raw_thread_url = entry.get("thread_url")
        thread_url = (
            normalize_http_url(str(raw_thread_url))
            if raw_thread_url is not None
            else None
        )
        post_id = entry.get("id")
        link = ""
        if thread_url and post_id is not None:
            parsed_thread_url = urlsplit(thread_url)
            thread_path = parsed_thread_url.path.rstrip("/").removesuffix("/latest")
            link = urlunsplit(
                (
                    parsed_thread_url.scheme,
                    parsed_thread_url.netloc,
                    f"{thread_path}/post-{post_id}",
                    "",
                    "",
                ),
            )

        content = entry.get("content", entry.get("text", ""))
        content = self._clean_xenforo_content(_quotes_as_markdown(str(content)))
        content = self._truncate(content)
        avatar = entry.get("user_avatar")

        return EntryData(
            title=str(title),
            link=link,
            description=content,
            author=str(author),
            timestamp=self._get_timestamp(entry),
            # The poster's avatar puts a face to the reply.
            image_url=normalize_remote_media_url(avatar)
            if isinstance(avatar, str)
            else None,
        )

    def _clean_xenforo_content(self, text: str) -> str:
        """Clean HTML and XenForo-specific markup from post content."""
        text = self._clean_html(text)
        text = text.replace("Кликни за повеќе...", "")
        return text.strip()

    def _get_timestamp(self, entry: Any) -> str | None:  # noqa: ANN401
        """Get ISO timestamp from a forum post."""
        if isinstance(entry, dict):
            for field in ("timestamp", "created_at", "date", "posted_at", "time"):
                if field in entry:
                    return self._parse_timestamp(entry[field])

        return None


def _previous_page_url(latest_url: str) -> str | None:
    """Return the page before the one that a thread's latest link leads to."""
    try:
        response = requests.head(
            latest_url,
            allow_redirects=False,
            timeout=REQUEST_TIMEOUT_SECONDS,
        )
    except requests.RequestException as error:
        raise FeedFetchError(
            "XenForo",
            type(error).__name__,
            retryable=True,
        ) from None
    target = urlsplit(urljoin(latest_url, response.headers.get("Location", "")))
    page = THREAD_PAGE_PATH.fullmatch(target.path)
    if (
        page is None
        or int(page["number"]) <= 1
        or target.netloc != urlsplit(latest_url).netloc
    ):
        return None
    path = f"{page['thread']}{int(page['number']) - 1}"
    return urlunsplit((target.scheme, target.netloc, path, "", ""))


def _quotes_as_markdown(html: str) -> str:
    """Turn each quoted post into a short Discord blockquote above the reply.

    XenForo renders a quote as its author's "X wrote:" header followed by the
    quoted text, which flattens into one run-on line before the reply itself.
    """
    if "bbCodeBlock--quote" not in html:
        return html
    soup = BeautifulSoup(html, "html.parser")
    quotes = soup.select("blockquote.bbCodeBlock--quote")
    # A quote of a quote reads as one: only the outermost quote is kept, without
    # the older quote nested inside it.
    for quote in [q for q in quotes if q.find_parent("blockquote") is None]:
        for nested in quote.select("blockquote"):
            nested.decompose()
        body = quote.select_one(".bbCodeBlock-expandContent") or quote.select_one(
            ".bbCodeBlock-content",
        )
        text = " ".join(body.get_text(" ").split()) if body is not None else ""
        if not text:
            quote.decompose()
            continue
        if len(text) > MAX_QUOTE_CHARACTERS:
            text = text[: MAX_QUOTE_CHARACTERS - 1].rstrip() + "…"
        name = quote.get("data-quote")
        lead = (
            f"**{MARKDOWN_SPECIAL.sub(r'\\\1', name.strip())}:** "
            if isinstance(name, str) and name.strip()
            else ""
        )
        quote.replace_with(f"\n> {lead}{text}\n\n")
    return str(soup)
