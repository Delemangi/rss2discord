"""Security advisory announcements from GitHub repositories."""

from __future__ import annotations

import re
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from typing import Final, final, override

from rss2discord.models import EntryData, EntryId, SourceMetric
from rss2discord.providers.github_advisories.bounds import (
    GITHUB_ADVISORIES_LABEL,
    MAX_LISTED_VERSIONS,
)
from rss2discord.providers.github_advisories.catalog import (
    AdvisorySource,
    fetch_advisories,
)
from rss2discord.providers.github_advisories.models import Advisory
from rss2discord.providers.github_advisories.versions import (
    describe_installed,
    installed_version,
)
from rss2discord.transports.base import ScraperStrategy

# Some projects write the fixed version as a range, such as ">= 0.18.4".
_AT_LEAST_RE: Final = re.compile(r"(?:>=|≥)\s*")


@dataclass(frozen=True, slots=True)
class AdvisoryEntry:
    advisory: Advisory
    repository: str
    installed: str | None = None


@final
class GitHubAdvisoriesStrategy(ScraperStrategy):
    """Announce each security advisory a repository publishes."""

    # A repository without matching advisories is a complete first scan, so the
    # first one after it is announced.
    seed_existing_on_first_fetch = True

    def __init__(
        self,
        is_shutdown_requested: Callable[[], bool] = lambda: False,
    ) -> None:
        self._is_shutdown_requested = is_shutdown_requested

    @override
    def fetch_entries(self, url: str) -> tuple[list[AdvisoryEntry], str]:
        source = AdvisorySource.from_url(url)
        advisories = fetch_advisories(source, self._is_shutdown_requested)
        installed = installed_version(source.repository)
        # Entries post in order, so the newest advisory goes last.
        return [
            AdvisoryEntry(advisory, source.repository, installed)
            for advisory in reversed(advisories)
        ], GITHUB_ADVISORIES_LABEL

    @override
    def get_entry_id(self, entry: AdvisoryEntry) -> EntryId:
        return EntryId(entry.advisory.id)

    @override
    def get_entry_data(self, entry: AdvisoryEntry) -> EntryData:
        advisory = entry.advisory
        packages = advisory.vulnerabilities or ()
        fixed = _versions(package.patched_versions for package in packages)
        metrics = (
            ("Severity", _severity(advisory)),
            (
                "Running",
                entry.installed and describe_installed(entry.installed, packages),
            ),
            ("Fixed in", _AT_LEAST_RE.sub("", fixed) or "Not listed"),
            (
                "Affected",
                _versions(package.vulnerable_version_range for package in packages),
            ),
            ("CVE", advisory.cve_id),
        )
        return EntryData(
            title=advisory.summary,
            link=(
                f"https://github.com/{entry.repository}"
                f"/security/advisories/{advisory.id}"
            ),
            description="",
            author="",
            timestamp=advisory.published_at.isoformat(),
            source_metrics=tuple(
                SourceMetric(label, value) for label, value in metrics if value
            ),
            accent_color=advisory.color,
        )


def _severity(advisory: Advisory) -> str:
    severity = (advisory.severity or "Not rated").capitalize()
    return severity if advisory.score is None else f"{severity} ({advisory.score:g})"


def _versions(values: Iterable[str | None]) -> str:
    """List each package's versions once, in source order."""
    names = list(dict.fromkeys(value.strip() for value in values if value))
    names = [name for name in names if name]
    hidden = len(names) - MAX_LISTED_VERSIONS
    listed = ", ".join(names[:MAX_LISTED_VERSIONS])
    return f"{listed} and {hidden} more" if hidden > 0 else listed
