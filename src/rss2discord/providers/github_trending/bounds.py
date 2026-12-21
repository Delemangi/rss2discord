"""Source constants and safety limits for GitHub Trending."""

from typing import Final

GITHUB_TRENDING_LABEL: Final = "GitHub Trending"
GITHUB_ORIGIN: Final = "https://github.com"
GITHUB_HOST: Final = "github.com"
GITHUB_TRENDING_PERIODS: Final = frozenset({"daily", "weekly", "monthly"})
GITHUB_AVATAR_URL: Final = "https://github.com/{owner}.png?size=128"
MAX_GITHUB_TRENDING_RESPONSE_BYTES: Final = 4 * 1024 * 1024
MAX_GITHUB_TRENDING_SCAN_SECONDS: Final = 60.0
