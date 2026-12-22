"""Fetch and parse the generated Awesome-Selfhosted list."""

from __future__ import annotations

import logging
import re
import time
from collections.abc import Callable
from typing import Final

from rss2discord.fetch_errors import FeedFetchError
from rss2discord.providers.awesome_selfhosted.bounds import (
    AWESOME_SELFHOSTED_LABEL,
    AWESOME_SELFHOSTED_URL,
    MALFORMED_ENTRY_SHARE,
    MAX_AWESOME_SELFHOSTED_RESPONSE_BYTES,
    MAX_AWESOME_SELFHOSTED_SCAN_SECONDS,
)
from rss2discord.providers.awesome_selfhosted.models import SelfHostedApp
from rss2discord.transports.paced_scan import PacedScan, PacedScanLimits

_ENTRY_RE: Final = re.compile(
    r"- \[(?P<name>[^\]]+)\]\((?P<url>https?://[^\s)]+)\)"
    r"(?P<warning> `⚠`)? - (?P<text>[^`]+)"
    r" `(?P<license>[^`]+)` `(?P<platform>[^`]+)`",
)
_LINK: Final = r"\[[^\]]+\]\([^\s)]+\)"
_LINKS_RE: Final = re.compile(rf" \({_LINK}(?:, {_LINK})*\)$")
_SOURCE_RE: Final = re.compile(r"\[Source Code\]\((https?://[^\s)]+)\)")

SCAN_LIMITS: Final = PacedScanLimits(
    label=AWESOME_SELFHOSTED_LABEL,
    max_seconds=MAX_AWESOME_SELFHOSTED_SCAN_SECONDS,
    max_bytes=MAX_AWESOME_SELFHOSTED_RESPONSE_BYTES,
    max_response_bytes=MAX_AWESOME_SELFHOSTED_RESPONSE_BYTES,
    accept="text/plain",
)

logger = logging.getLogger(__name__)


class AwesomeSelfhostedClient:
    def __init__(self, sleep: Callable[[float], None] = time.sleep) -> None:
        self._sleep = sleep

    def fetch_apps(
        self,
        url: str,
        is_shutdown_requested: Callable[[], bool] = lambda: False,
    ) -> tuple[SelfHostedApp, ...]:
        if url != AWESOME_SELFHOSTED_URL:
            raise FeedFetchError(AWESOME_SELFHOSTED_LABEL, "InvalidUrl")
        content = PacedScan(SCAN_LIMITS, is_shutdown_requested, self._sleep).fetch(url)
        return parse_app_list(content)


def parse_app_list(content: bytes) -> tuple[SelfHostedApp, ...]:
    """Return every app in the Software section, once per name."""
    try:
        lines = content.decode("utf-8").splitlines()
    except UnicodeDecodeError:
        raise FeedFetchError(AWESOME_SELFHOSTED_LABEL, "InvalidResponse") from None
    apps: dict[str, SelfHostedApp] = {}
    malformed = 0
    in_software = False
    category = ""
    for line in lines:
        if line.startswith("## "):
            in_software = line == "## Software"
        elif not in_software:
            continue
        elif line.startswith("### "):
            category = line.removeprefix("### ").strip()
        elif line.startswith("- "):
            app = _parse_entry(line, category)
            if app is None:
                malformed += 1
            else:
                apps.setdefault(app.name.casefold(), app)
    if not apps or malformed * MALFORMED_ENTRY_SHARE > len(apps):
        raise FeedFetchError(AWESOME_SELFHOSTED_LABEL, "InvalidResponse")
    if malformed:
        logger.warning("Skipped %d malformed Awesome-Selfhosted entries", malformed)
    return tuple(apps.values())


def _parse_entry(line: str, category: str) -> SelfHostedApp | None:
    entry = _ENTRY_RE.fullmatch(line.rstrip())
    if entry is None:
        return None
    text = entry["text"]
    links = _LINKS_RE.search(text)
    source = _SOURCE_RE.search(links[0]) if links else None
    return SelfHostedApp(
        name=entry["name"],
        url=entry["url"],
        category=category,
        description=text[: links.start()] if links else text,
        license=entry["license"],
        platform=entry["platform"],
        source_url=source[1] if source else None,
        needs_proprietary_service=entry["warning"] is not None,
    )
