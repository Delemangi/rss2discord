"""Validated security advisories of one GitHub repository."""

from __future__ import annotations

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field

from rss2discord.providers.github_advisories.bounds import (
    SEVERITY_COLORS,
    SEVERITY_RANKS,
)


class CvssScore(BaseModel):
    model_config = ConfigDict(extra="ignore", frozen=True)

    score: float | None = None


class CvssScores(BaseModel):
    model_config = ConfigDict(extra="ignore", frozen=True)

    cvss_v3: CvssScore | None = None
    cvss_v4: CvssScore | None = None


class AffectedPackage(BaseModel):
    model_config = ConfigDict(extra="ignore", frozen=True)

    vulnerable_version_range: str | None = None
    patched_versions: str | None = None


class Advisory(BaseModel):
    model_config = ConfigDict(extra="ignore", frozen=True)

    id: str = Field(alias="ghsa_id", pattern=r"^GHSA(-[a-z0-9]{4}){3}$")
    cve_id: str | None = None
    summary: str = Field(min_length=1, max_length=2000)
    severity: str | None = None
    published_at: AwareDatetime
    withdrawn_at: AwareDatetime | None = None
    vulnerabilities: tuple[AffectedPackage, ...] | None = None
    cvss_severities: CvssScores | None = None

    @property
    def severity_rank(self) -> int:
        """Rank an unrated advisory highest, so it is never hidden."""
        return SEVERITY_RANKS.get(self.severity or "", max(SEVERITY_RANKS.values()))

    @property
    def color(self) -> int | None:
        return SEVERITY_COLORS.get(self.severity or "")

    @property
    def score(self) -> float | None:
        scores = self.cvss_severities
        if scores is None:
            return None
        return next(
            (
                rating.score
                for rating in (scores.cvss_v4, scores.cvss_v3)
                if rating is not None and rating.score
            ),
            None,
        )
