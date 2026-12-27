"""Generic tweets strategy backed by a Nitter RSS profile feed."""

import logging
import re
import time
from collections.abc import Callable
from dataclasses import replace
from datetime import UTC, datetime
from http import HTTPStatus
from threading import Lock
from typing import Any, Final, cast, final, override
from urllib.parse import unquote, urlsplit, urlunsplit

from rss2discord.fetch_errors import FeedFetchError
from rss2discord.models import EntryData, EntryId
from rss2discord.retries import FeedFetchInterruptedError
from rss2discord.transports.base import ScraperStrategy
from rss2discord.transports.rss import RSSStrategy
from rss2discord.url_normalization import normalize_remote_media_url

logger = logging.getLogger(__name__)

TWEETS_FALLBACK_LABEL: Final = "Tweets"
TWEETS_MEDIA_TITLE: Final = "Media tweet"
TWEET_TITLE_LIMIT: Final = 160
REPLY_TITLE_PREFIX: Final = "R to @"
PINNED_TITLE_PREFIX: Final = "Pinned: "
RETWEET_BY_PREFIX: Final = "RT by @"
LEGACY_RETWEET_PREFIX: Final = "RT @"
RETWEET_TITLE_PREFIXES: Final = (RETWEET_BY_PREFIX, LEGACY_RETWEET_PREFIX)
REPOST_LABEL: Final = "Reposted"
QUOTE_TITLE_LABEL: Final = "Quoted @"
NITTER_LINK_LABEL: Final = "Nitter"
X_STATUS_PATH_SEGMENTS: Final = 3
X_HANDLE: Final = re.compile(r"[A-Za-z0-9_]{1,15}")
# A first sentence of at least 20 characters, so "e.g." or "lol." never heads.
TWEET_LEAD_SENTENCE: Final = re.compile(r"(.{20,}?[.!?])\s+(\S.*)", re.DOTALL)
# A Nitter instance can refuse the crawler or report an unknown profile while
# another instance still serves it. These statuses are instance-local, so try
# the next one. If every instance reports them, the feed still fails.
NITTER_FAILOVER_STATUS_CODES: Final = frozenset({403, 404})
# Parse failures of a response that is no feed at all, such as a bot-check page.
NITTER_FAILOVER_CAUSES: Final = frozenset(
    {"SAXParseException", "NonXMLContentType", "CharacterEncodingUnknown"},
)
# Nitter spells a link in full in the title and shortens it in the text.
TWEET_LINK: Final = re.compile(r"(?:https?://|\b[\w-]+(?:\.[\w-]+)+/)\S*")
# Nitter titles a tweet without text after its attachment.
MEDIA_ONLY_TITLES: Final = frozenset({"image", "video", "gif"})
EMPTY_TITLES: Final = frozenset({"", "...", "…", "No Title"})
NITTER_STATUS_LINK: Final = re.compile(
    r"https?://[^\s/]+/[^\s/]+/status/\d+(?:#m)?\s*$",
    re.IGNORECASE,
)
NITTER_MEDIA_LABEL: Final = re.compile(
    r"(?m)^\s*(?:Video|Image)\s*$",
    re.IGNORECASE,
)
NITTER_FALLBACK_HOSTS: Final = (
    "nitter.netbub.com",
    "nitter.kareem.one",
    "nitter.mie.foundation",
)
ATTACHED_MEDIA_PATH_HINTS: Final = (
    "/pic/media",
    "/pic/amplify_video_thumb",
    "/pic/ext_tw_video_thumb",
    "/pic/tweet_video_thumb",
)
# Skip an instance that just failed for this long, or for its Retry-After up
# to the cap, so later scans start with an instance that is likely to answer.
NITTER_INSTANCE_COOLDOWN_SECONDS: Final = 900.0
MAX_NITTER_INSTANCE_COOLDOWN_SECONDS: Final = 3_600.0
_LOGGED_FAILOVERS: set[tuple[str, str]] = set()


def _candidate_urls(url: str) -> tuple[str, ...]:
    """Return the configured Nitter URL followed by known fallback instances."""
    try:
        parsed = urlsplit(url)
        port = parsed.port
    except ValueError:
        return (url,)
    host = parsed.hostname
    if host is None:
        return (url,)
    host = host.casefold()
    candidates = [url]
    for fallback_host in NITTER_FALLBACK_HOSTS:
        if fallback_host == host:
            continue
        netloc = fallback_host
        if port is not None:
            netloc = f"{fallback_host}:{port}"
        candidates.append(urlunsplit(parsed._replace(netloc=netloc)))
    return tuple(candidates)


def _candidate_host(candidate: str) -> str | None:
    try:
        host = urlsplit(candidate).hostname
    except ValueError:
        return None
    return None if host is None else host.casefold()


class NitterInstancePreference:
    """Prefer the instance that last answered and skip recently failed ones."""

    def __init__(self, clock: Callable[[], float] = time.monotonic) -> None:
        self._clock = clock
        self._lock = Lock()
        self._preferred_host: str | None = None
        self._cooldown_until: dict[str, float] = {}

    def order(self, candidates: tuple[str, ...]) -> tuple[str, ...]:
        """Put the preferred instance first and cooling instances last."""
        now = self._clock()
        with self._lock:
            preferred = self._preferred_host
            cooling = {
                host for host, until in self._cooldown_until.items() if until > now
            }

        def rank(item: tuple[int, str]) -> tuple[int, int, int]:
            index, candidate = item
            host = _candidate_host(candidate)
            return (
                1 if host in cooling else 0,
                0 if host is not None and host == preferred else 1,
                index,
            )

        return tuple(
            candidate for _, candidate in sorted(enumerate(candidates), key=rank)
        )

    def record_failure(self, candidate: str, error: FeedFetchError) -> None:
        host = _candidate_host(candidate)
        if host is None:
            return
        delay = error.retry_after or NITTER_INSTANCE_COOLDOWN_SECONDS
        delay = min(max(delay, 0.0), MAX_NITTER_INSTANCE_COOLDOWN_SECONDS)
        with self._lock:
            self._cooldown_until[host] = self._clock() + delay
            if self._preferred_host == host:
                self._preferred_host = None

    def record_success(self, candidate: str) -> None:
        host = _candidate_host(candidate)
        if host is None:
            return
        with self._lock:
            self._preferred_host = host
            self._cooldown_until.pop(host, None)


def _log_failover(url: str, candidate: str) -> None:
    pair = (url, candidate)
    if pair in _LOGGED_FAILOVERS:
        return
    _LOGGED_FAILOVERS.add(pair)
    logger.warning("Nitter instance failed over: %s -> %s", url, candidate)


def _public_tweet_link(link: str) -> str:
    """Keep the public Nitter tweet link and drop its media fragment."""
    try:
        parsed = urlsplit(link)
    except ValueError:
        return link
    if parsed.scheme.casefold() == "http":
        parsed = parsed._replace(scheme="https")
    return urlunsplit(parsed._replace(fragment=""))


def _x_status_link(link: str) -> str | None:
    """Return the x.com address of a Nitter status link.

    Nitter instances come and go, and a card's link dies with its instance, so
    the card links to x.com and keeps the Nitter link as a secondary one.
    """
    try:
        parsed = urlsplit(link)
    except ValueError:
        return None
    segments = [segment for segment in parsed.path.split("/") if segment]
    if segments[:2] == ["i", "web"]:
        segments = segments[2:]
        if (
            segments[:1] == ["status"]
            and len(segments) == X_STATUS_PATH_SEGMENTS - 1
            and segments[1].isdigit()
        ):
            return f"https://x.com/i/web/status/{segments[1]}"
        return None
    if (
        len(segments) != X_STATUS_PATH_SEGMENTS
        or segments[1] != "status"
        or not X_HANDLE.fullmatch(segments[0])
        or not segments[2].isdigit()
    ):
        return None
    return f"https://x.com/{segments[0]}/status/{segments[2]}"


def _canonical_tweet_media_url(url: str) -> str:
    """Prefer Twitter's CDN over a Nitter instance's image proxy."""
    try:
        parsed = urlsplit(url)
    except ValueError:
        return url
    if not parsed.path.startswith("/pic/"):
        return url
    decoded = unquote(parsed.path[len("/pic/") :])
    if (
        not decoded
        or decoded.startswith(("http://", "https://"))
        or ".." in decoded
        or "\\" in decoded
    ):
        return url
    canonical = normalize_remote_media_url(f"https://pbs.twimg.com/{decoded}")
    return canonical or url


def _tweet_image_urls(entry: Any, rss: RSSStrategy) -> tuple[str, ...]:  # noqa: ANN401
    raw_html = entry.get("summary", entry.get("description", ""))
    if not raw_html:
        return ()
    urls = rss.inline_image_urls(str(raw_html), upgrade_http=True)
    attached = tuple(url for url in urls if _is_attached_media(url))
    return tuple(_canonical_tweet_media_url(url) for url in (attached or urls))


def _is_attached_media(url: str) -> bool:
    path = urlsplit(url).path
    return any(hint in path for hint in ATTACHED_MEDIA_PATH_HINTS)


def _clean_description(description: str) -> str:
    """Drop Nitter-only media labels, status links, and excess blank lines."""
    cleaned = NITTER_STATUS_LINK.sub("", description)
    cleaned = NITTER_MEDIA_LABEL.sub("", cleaned)
    cleaned = re.sub(r"\s\ufffd\s", " · ", cleaned)
    cleaned = re.sub(r"\n{3,}", "\n\n", cleaned)
    return cleaned.rstrip(" \t\r\n·•—–-\ufffd").strip()


def _clean_card(text: str) -> str:
    """Drop Nitter's generic Link label from a link-card body."""
    cleaned = re.sub(r"(?im)^\s*link\s*$", "", text)
    cleaned = re.sub(r"\n+", "\n\n", cleaned)
    return cleaned.strip()


def _split_summary(entry: Any, rss: RSSStrategy) -> tuple[str, str]:  # noqa: ANN401
    """Return the tweet text and any link-card text from Nitter's summary."""
    raw = entry.get("summary", entry.get("description", ""))
    if not raw:
        return "", ""
    parts = re.split(
        r"<hr\s*/?>",
        str(raw),
        maxsplit=1,
        flags=re.IGNORECASE,
    )
    tweet_text = _clean_description(rss.clean_description(parts[0]))
    card_text = (
        _clean_card(_clean_description(rss.clean_description(parts[1])))
        if len(parts) > 1
        else ""
    )
    return tweet_text, card_text


def _clip_title(title: str) -> tuple[str, bool]:
    """Compact the title and clip only when the full tweet needs a body."""
    compact = " ".join(title.split())
    if len(compact) <= TWEET_TITLE_LIMIT:
        return compact, False
    clipped = (
        compact[: TWEET_TITLE_LIMIT - 1]
        .rsplit(" ", 1)[0]
        .rstrip(
            " .,;:!?-",
        )
    )
    if not clipped:
        clipped = compact[: TWEET_TITLE_LIMIT - 1].rstrip()
    return f"{clipped}…", True


def _lead_and_rest(text: str) -> tuple[str, str] | None:
    """Split a long tweet into a short heading and the text that follows it.

    The first line becomes the heading when it fits, otherwise the first
    sentence does, so the card never repeats the heading in its body. Returns
    ``None`` when neither fits, leaving the caller to clip.
    """
    stripped = text.strip()
    first_line, _, after_line = stripped.partition("\n")
    first_line = " ".join(first_line.split())
    if first_line and after_line.strip() and len(first_line) <= TWEET_TITLE_LIMIT:
        return first_line, after_line.strip()
    sentence = TWEET_LEAD_SENTENCE.match(stripped)
    if sentence is not None:
        lead = " ".join(sentence.group(1).split())
        rest = sentence.group(2).strip()
        if rest and len(lead) <= TWEET_TITLE_LIMIT:
            return lead, rest
    return None


def _normalized(text: str) -> str:
    return " ".join(TWEET_LINK.sub("", text).split()).casefold()


def _retweet_payload(title: str) -> str:
    """Return the tweet text embedded in a retweet or reply title."""
    for prefix in (*RETWEET_TITLE_PREFIXES, QUOTE_TITLE_LABEL, REPLY_TITLE_PREFIX):
        if not title.startswith(prefix):
            continue
        remainder = title[len(prefix) :]
        _, separator, payload = remainder.partition(": ")
        return payload if separator else remainder
    if title.startswith(PINNED_TITLE_PREFIX):
        return title[len(PINNED_TITLE_PREFIX) :].strip()
    return title


def _quoted_handle(title: str) -> str | None:
    """Return the quoted account handle from a quote-tweet title."""
    if not title.startswith(LEGACY_RETWEET_PREFIX):
        return None
    remainder = title[len(LEGACY_RETWEET_PREFIX) :]
    handle = remainder.split(":", 1)[0].strip().lstrip("@")
    return handle or None


def _link_handle(link: str) -> str | None:
    """Return the author segment from a Nitter status link."""
    try:
        parsed = urlsplit(link)
    except ValueError:
        return None
    segments = [segment for segment in parsed.path.split("/") if segment]
    if len(segments) < 2 or "status" not in segments:
        return None
    author = segments[0].lstrip("@").strip()
    if not author or author.casefold() == "i":
        return None
    return author


def _is_quote_tweet(entry: Any) -> bool:  # noqa: ANN401
    """Return whether a legacy RT title is a quote tweet, not a retweet.

    Nitter labels quote tweets ``RT @quoted: text`` but keeps the profile's own
    status link, while retweets point at the original author's status.
    """
    title = str(entry.get("title", "")).strip()
    quoted = _quoted_handle(title)
    if quoted is None:
        return False
    author = _link_handle(str(entry.get("link", "")))
    return author is not None and author.casefold() != quoted.casefold()


def _is_retweet(entry: Any) -> bool:  # noqa: ANN401
    title = str(entry.get("title", "")).strip()
    if title.startswith(RETWEET_BY_PREFIX):
        return True
    if title.startswith(LEGACY_RETWEET_PREFIX):
        return not _is_quote_tweet(entry)
    return False


def _is_pinned(entry: Any) -> bool:  # noqa: ANN401
    return str(entry.get("title", "")).strip().startswith(PINNED_TITLE_PREFIX)


def _published_at(timestamp: str | None) -> datetime | None:
    if timestamp is None:
        return None
    try:
        published_at = datetime.fromisoformat(timestamp)
    except ValueError:
        return None
    return published_at if published_at.tzinfo is not None else None


def _latest(first: datetime | None, second: datetime | None) -> datetime | None:
    return max((date for date in (first, second) if date is not None), default=None)


def _tweet_body(
    title_source: str,
    tweet_text: str,
    card_text: str,
    *,
    title_clipped: bool,
) -> str:
    """Keep only content the title does not already carry."""
    parts: list[str] = []
    title_payload = _retweet_payload(title_source)
    tweet_payload = _retweet_payload(tweet_text)
    if tweet_payload and (
        title_clipped or _normalized(title_payload) != _normalized(tweet_payload)
    ):
        parts.append(tweet_payload)
    if card_text:
        parts.append(card_text)
    return "\n\n".join(parts).strip()


def _split_long_tweet(
    title_source: str,
    tweet_text: str,
    card_text: str,
    *,
    fallback: tuple[str, str],
) -> tuple[str, str]:
    """Head a long tweet with its first line or sentence, not a clipped copy."""
    title_payload = _retweet_payload(title_source)
    tweet_payload = _retweet_payload(tweet_text)
    if not tweet_payload or _normalized(title_payload) != _normalized(tweet_payload):
        return fallback
    split = _lead_and_rest(tweet_payload) or _continuation(fallback[0], tweet_payload)
    if split is None:
        return fallback
    lead, rest = split
    prefix = title_source[: len(title_source) - len(title_payload)]
    heading = f"{prefix}{lead}"
    if len(heading) > TWEET_TITLE_LIMIT:
        return fallback
    body = "\n\n".join(part for part in (rest, card_text) if part).strip()
    return heading, body


def _continuation(clipped_title: str, tweet_payload: str) -> tuple[str, str] | None:
    """Continue a clipped heading in the body instead of repeating it.

    For a long tweet with no short first line or sentence, the heading ends in
    an ellipsis and the body picks up from the next word.
    """
    if not clipped_title.endswith("…"):
        return None
    heading_words = _retweet_payload(clipped_title.removesuffix("…")).split()
    words = list(re.finditer(r"\S+", tweet_payload))
    if not heading_words or len(words) <= len(heading_words):
        return None
    if [word.group(0) for word in words[: len(heading_words) - 1]] != heading_words[
        :-1
    ]:
        return None
    rest = tweet_payload[words[len(heading_words)].start() :].strip()
    return _retweet_payload(clipped_title), f"…{rest}"


def _tweet_links(nitter_link: str) -> tuple[str, str | None]:
    """Return the card link and, when it moved to x.com, the Nitter link."""
    public_link = _public_tweet_link(nitter_link)
    x_link = _x_status_link(public_link)
    if x_link is None:
        return public_link, None
    return x_link, public_link


def _fallback_title(title: str, description: str) -> str:
    stripped = title.strip()
    if stripped not in EMPTY_TITLES:
        return stripped
    first_line = next(
        (line.strip() for line in description.splitlines() if line.strip()),
        "",
    )
    return first_line[:120] if first_line else TWEETS_MEDIA_TITLE


def _media_only_title(title: str, entry: Any) -> str:  # noqa: ANN401
    """Replace the attachment type that Nitter shows for a tweet without text."""
    payload = _retweet_payload(title)
    if payload.strip().casefold() not in MEDIA_ONLY_TITLES:
        return title
    author = _link_handle(str(entry.get("link", "")))
    if _is_retweet(entry) and author is not None:
        return f"Retweeted @{author}"
    return f"{title.removesuffix(payload)}{TWEETS_MEDIA_TITLE}"


@final
class TweetsStrategy(ScraperStrategy):
    """Keep original tweets from a Nitter profile feed."""

    seed_existing_on_first_fetch = True

    def __init__(
        self,
        *,
        include_retweets: bool = False,
        include_replies: bool = False,
        include_pinned: bool = False,
        instances: NitterInstancePreference | None = None,
    ) -> None:
        self._rss = RSSStrategy()
        self._instances = instances or NitterInstancePreference()
        self._include_retweets = include_retweets
        self._include_replies = include_replies
        self._include_pinned = include_pinned
        self._recorded_ids: set[str] = set()
        self._retweeted_at: dict[EntryId, datetime] = {}

    @override
    def restore_position(
        self,
        url: str,
        load_delivered_ids: Callable[[], set[str]],
    ) -> None:
        if self._include_retweets:
            self._recorded_ids = load_delivered_ids()

    @override
    def fetch_entries(self, url: str) -> tuple[list[Any], str]:
        last_error: FeedFetchError | None = None
        for candidate in self._instances.order(_candidate_urls(url)):
            try:
                entries, source_title = self._rss.fetch_entries(candidate)
            except FeedFetchInterruptedError:
                raise
            except FeedFetchError as error:
                # An instance that answers with something other than a feed,
                # such as a bot-check page, may be alone in doing so.
                if (
                    not error.retryable
                    and error.status_code not in NITTER_FAILOVER_STATUS_CODES
                    and error.cause_type not in NITTER_FAILOVER_CAUSES
                ):
                    raise
                self._instances.record_failure(candidate, error)
                last_error = error
                continue
            self._instances.record_success(candidate)
            if candidate != url:
                _log_failover(url, candidate)
            filtered = [entry for entry in entries if not self._is_excluded(entry)]
            self._date_retweets(filtered)
            return filtered, source_title or TWEETS_FALLBACK_LABEL
        if last_error is None:
            raise FeedFetchError("Tweets", "NoNitterInstance")
        if last_error.status_code == HTTPStatus.FORBIDDEN:
            # A plain 403 pauses the feed for hours. Instances recover sooner,
            # and each one already has its own cooldown.
            raise FeedFetchError(last_error.strategy, "AllInstancesRefused")
        raise last_error

    def _date_retweets(self, entries: list[Any]) -> None:
        """Work out when each retweet was made.

        Nitter dates a retweet by its original tweet, so a retweet of an older
        tweet would look too old to post. The entries themselves run from the
        oldest activity to the newest. A retweet after every recorded entry is
        therefore new, and any other one is at least as recent as the entries
        before it.
        """
        now = datetime.now(UTC)
        listed = [
            (self._rss.get_entry_id(entry), entry)
            for entry in entries
            if not _is_pinned(entry)
        ]
        newest_recorded = max(
            (
                index
                for index, (entry_id, _) in enumerate(listed)
                if entry_id in self._recorded_ids
            ),
            default=len(listed),
        )
        dated: dict[EntryId, datetime] = {}
        latest_before: datetime | None = None
        for index, (entry_id, entry) in enumerate(listed):
            latest_before = _latest(
                latest_before,
                _published_at(self._rss.get_entry_timestamp(entry)),
            )
            if entry_id is None or not _is_retweet(entry):
                continue
            retweeted_at = now if index > newest_recorded else latest_before
            if retweeted_at is not None:
                dated[entry_id] = retweeted_at
        # Earlier results win, so a retweet whose delivery failed stays new.
        self._retweeted_at = {
            entry_id: retweeted_at
            for entry_id, retweeted_at in (dated | self._retweeted_at).items()
            if entry_id not in self._recorded_ids
        }

    @override
    def get_entry_id(self, entry: Any) -> EntryId | None:
        return self._rss.get_entry_id(entry)

    @override
    def get_entry_data(self, entry: Any) -> EntryData:
        data = self._rss.get_entry_data(entry)
        tweet_text, card_text = _split_summary(entry, self._rss)
        tweet_text = tweet_text or _clean_description(data.description)
        title_source = _fallback_title(data.title, tweet_text)
        if not tweet_text:
            title_source = _media_only_title(title_source, entry)
        if _is_quote_tweet(entry) and title_source.startswith(LEGACY_RETWEET_PREFIX):
            title_source = (
                f"{QUOTE_TITLE_LABEL}{title_source[len(LEGACY_RETWEET_PREFIX) :]}"
            )
        reposted = _is_retweet(entry)
        if reposted:
            title_source = _retweet_payload(title_source) or title_source
        title, title_clipped = _clip_title(title_source)
        description = _tweet_body(
            title_source,
            tweet_text,
            card_text,
            title_clipped=title_clipped,
        )
        if title_clipped:
            title, description = _split_long_tweet(
                title_source,
                tweet_text,
                card_text,
                fallback=(title, description),
            )
        link, nitter_link = _tweet_links(data.link)
        entry_id = self.get_entry_id(entry)
        retweeted_at = (
            self._retweeted_at.get(entry_id)
            if entry_id is not None and reposted
            else None
        )
        images = _tweet_image_urls(entry, self._rss)
        if not images and data.image_url is not None:
            images = (data.image_url,)
        return cast(
            EntryData,
            replace(
                data,
                title=title,
                description=description,
                link=link,
                discussion_url=nitter_link,
                discussion_label=NITTER_LINK_LABEL if nitter_link else None,
                image_url=images[0] if images else None,
                image_urls=images,
                categories=(
                    (*data.categories, REPOST_LABEL) if reposted else data.categories
                ),
                timestamp=(
                    retweeted_at.isoformat() if retweeted_at else data.timestamp
                ),
            ),
        )

    def _is_excluded(self, entry: Any) -> bool:  # noqa: ANN401
        title = str(entry.get("title", "")).strip()
        if not self._include_replies and title.startswith(REPLY_TITLE_PREFIX):
            return True
        if not self._include_pinned and _is_pinned(entry):
            return True
        return not self._include_retweets and _is_retweet(entry)
