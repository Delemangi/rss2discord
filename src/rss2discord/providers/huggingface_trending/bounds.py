"""Source constants and safety limits for Hugging Face trending models."""

from typing import Final
from urllib.parse import urlencode

HUGGINGFACE_TRENDING_LABEL: Final = "Hugging Face Trending"
HUGGINGFACE_ORIGIN: Final = "https://huggingface.co"
HUGGINGFACE_TRENDING_URL: Final = f"{HUGGINGFACE_ORIGIN}/models"
HUGGINGFACE_AVATAR_URL: Final = f"{HUGGINGFACE_ORIGIN}/api/avatars/{{owner}}"
# Matches the first page of the site's own trending list.
HUGGINGFACE_TRENDING_MODELS: Final = 30
HUGGINGFACE_API_URL: Final = f"{HUGGINGFACE_ORIGIN}/api/models?" + urlencode(
    {
        "sort": "trendingScore",
        "limit": HUGGINGFACE_TRENDING_MODELS,
        "expand[]": ("likes", "downloads", "pipeline_tag", "tags", "gated"),
    },
    doseq=True,
)
MAX_HUGGINGFACE_RESPONSE_BYTES: Final = 4 * 1024 * 1024
MAX_HUGGINGFACE_SCAN_SECONDS: Final = 60.0
