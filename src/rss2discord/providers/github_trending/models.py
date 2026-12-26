"""Repositories listed on a GitHub Trending page."""

from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class TrendingRepository:
    owner: str
    name: str
    description: str
    language: str | None
    language_color: int | None
    stars: str | None
    # Stars gained in the listed period, such as "1,919 today".
    gained: str | None

    @property
    def full_name(self) -> str:
        return f"{self.owner}/{self.name}"

    @property
    def gained_stars(self) -> int | None:
        count = (self.gained or "").partition(" ")[0].replace(",", "")
        return int(count) if count else None
