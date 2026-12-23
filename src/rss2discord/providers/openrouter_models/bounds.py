"""Immutable request and response limits for the OpenRouter model feed."""

from typing import Final

OPENROUTER_LABEL: Final = "OpenRouter"
OPENROUTER_HOST: Final = "openrouter.ai"
OPENROUTER_MODELS_PATH: Final = "/api/v1/models"
OPENROUTER_MODELS_URL: Final = f"https://{OPENROUTER_HOST}{OPENROUTER_MODELS_PATH}"
MAX_OPENROUTER_RESPONSE_BYTES: Final = 8 * 1024 * 1024
MAX_OPENROUTER_PRICE_SNAPSHOTS: Final = 5_000
