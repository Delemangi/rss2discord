"""Immutable request, budget, and wait limits for the Bright Data API."""

from typing import Final

BRIGHTDATA_LABEL: Final = "Bright Data"
BRIGHTDATA_API_KEY_ENV: Final = "BRIGHTDATA_API_KEY"
BRIGHTDATA_API_ORIGIN: Final = "https://api.brightdata.com/datasets/v3"
# The Fetch API returns one page for one credit. The Reddit dataset charges for
# every post instead and visits each one, which took up to seven minutes.
BRIGHTDATA_FETCH_DATASET: Final = "gd_m6gjtfmeh43we6cqc"
# One response of this endpoint lists the 25 newest posts; the subreddit page
# itself holds only the first three.
BRIGHTDATA_REDDIT_LISTING_URL: Final = (
    "https://www.reddit.com/svc/shreddit/community-more-posts/new/?name={subreddit}"
)
# The free tier is 5,000 credits a month, and going over it suspends the
# account.
BRIGHTDATA_MONTHLY_CREDIT_LIMIT: Final = 4_900
BRIGHTDATA_USAGE_PAGE_SIZE: Final = 1_000
BRIGHTDATA_REQUEST_SECONDS: Final = 30.0
BRIGHTDATA_POLL_SECONDS: Final = 5.0
# About one page in ten is Reddit's empty welcome page instead of the listing.
# A second page costs another credit but saves waiting for the next scan.
BRIGHTDATA_PAGE_ATTEMPTS: Final = 2
# Pages took 30 to 105 seconds when measured. The scheduler waits meanwhile, so
# a slower page is given up and the next scheduled scan tries again.
BRIGHTDATA_MAX_POLLS: Final = 36
MAX_BRIGHTDATA_RESPONSE_BYTES: Final = 16 * 1024 * 1024
BRIGHTDATA_STREAM_CHUNK_BYTES: Final = 64 * 1024
