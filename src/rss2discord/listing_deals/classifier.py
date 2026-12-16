"""Ask an OpenAI-compatible model what a marketplace listing is selling."""

import json
import logging
from dataclasses import dataclass
from typing import Final, Literal
from uuid import uuid4

import requests

logger = logging.getLogger(__name__)

REQUEST_TIMEOUT_SECONDS: Final = 60
MAX_OUTPUT_TOKENS: Final = 1500
# One retry covers the occasional malformed or dropped response.
MAX_ATTEMPTS: Final = 2
MAX_ITEM_CHARACTERS: Final = 120
MAX_DESCRIPTION_CHARACTERS: Final = 1200

type Condition = Literal["new", "used", "unknown"]

SYSTEM_PROMPT: Final = """\
You classify Macedonian classified ads from Pazar3 and Reklama5. Titles and \
descriptions are in Macedonian, often transliterated into Latin letters.

Return JSON with these fields:
- "offer": true only when a private seller sells one specific, real product at \
the stated price. Use false for wanted or buying ads ("kupuvam", "baram", \
"otkup"), swaps only, services, repairs, rentals, replicas or copies \
("kopija", "replika", "AAA"), broken or for-parts items, bundles of different \
products, shop or dealer stock lists, and placeholder prices (such as 1 EUR \
or 1 MKD) that are not the real price.
- "item": when offer is true, the product in canonical lowercase English: \
brand, model, and only the variant details the ad states that set the price \
(storage, RAM and CPU for laptops, edition), for example "apple iphone 16 pro \
128gb", "sony playstation 5 slim digital", or "lenovo ideapad 3 i3 8gb 512gb". \
Never guess a variant the ad does not state. Omit colour, condition, warranty, \
and seller words. Use null when the exact model is unclear or offer is false.
- "condition": "new" for sealed or unused, "used", or "unknown".

New products are released after your training data ends, so never reject a \
model because you do not know it."""

RESPONSE_SCHEMA: Final = {
    "type": "object",
    "additionalProperties": False,
    "required": ["offer", "item", "condition"],
    "properties": {
        "offer": {"type": "boolean"},
        "item": {"type": ["string", "null"]},
        "condition": {"type": "string", "enum": ["new", "used", "unknown"]},
    },
}


class ListingClassifierError(Exception):
    """The model could not classify a listing; the listing is skipped."""


@dataclass(frozen=True, slots=True)
class ListingText:
    category: str
    title: str
    price: str
    description: str


@dataclass(frozen=True, slots=True)
class ListingClassification:
    offer: bool
    item: str | None
    condition: Condition


class OpenAICompatibleListingClassifier:
    """Classify one listing per request against a chat-completions endpoint."""

    def __init__(
        self,
        *,
        session: requests.Session,
        base_url: str,
        model: str,
        api_key: str,
    ) -> None:
        self._session = session
        self._url = f"{base_url.rstrip('/')}/chat/completions"
        self._model = model
        self._headers = {
            "Authorization": f"Bearer {api_key}",
            "User-Agent": "rss2discord",
            # OpenCode routes and caches requests by a stable session.
            "x-opencode-session": str(uuid4()),
        }

    def classify(self, listing: ListingText) -> ListingClassification:
        for attempt in range(MAX_ATTEMPTS):
            try:
                return self._classify_once(listing)
            except ListingClassifierError:
                if attempt + 1 == MAX_ATTEMPTS:
                    raise
        raise AssertionError("unreachable")

    def _classify_once(self, listing: ListingText) -> ListingClassification:
        body = {
            "model": self._model,
            "reasoning_effort": "low",
            "max_tokens": MAX_OUTPUT_TOKENS,
            "messages": [
                {"role": "system", "content": SYSTEM_PROMPT},
                {"role": "user", "content": _user_prompt(listing)},
            ],
            "response_format": {
                "type": "json_schema",
                "json_schema": {
                    "name": "listing",
                    "strict": True,
                    "schema": RESPONSE_SCHEMA,
                },
            },
        }
        try:
            response = self._session.post(
                self._url,
                json=body,
                headers=self._headers,
                timeout=REQUEST_TIMEOUT_SECONDS,
            )
        except requests.RequestException as error:
            raise ListingClassifierError(type(error).__name__) from None
        if response.status_code != requests.codes.ok:
            raise ListingClassifierError(f"HTTP {response.status_code}")
        try:
            content = response.json()["choices"][0]["message"]["content"]
            return parse_classification(json.loads(content))
        except (KeyError, IndexError, TypeError, ValueError) as error:
            raise ListingClassifierError(type(error).__name__) from None


def _user_prompt(listing: ListingText) -> str:
    description = listing.description[:MAX_DESCRIPTION_CHARACTERS]
    return (
        f"Category: {listing.category}\n"
        f"Title: {listing.title}\n"
        f"Price: {listing.price}\n"
        f"Description: {description}"
    )


def parse_classification(payload: object) -> ListingClassification:
    """Validate the model's JSON instead of trusting the schema was honoured."""
    if not isinstance(payload, dict):
        raise TypeError("classification must be an object")
    offer = payload.get("offer")
    item = payload.get("item")
    condition = payload.get("condition")
    if not isinstance(offer, bool):
        raise TypeError("offer must be a boolean")
    if condition not in {"new", "used", "unknown"}:
        raise ValueError("unknown condition")
    normalized = " ".join(item.casefold().split()) if isinstance(item, str) else ""
    if not offer or not normalized or len(normalized) > MAX_ITEM_CHARACTERS:
        return ListingClassification(offer=False, item=None, condition=condition)
    return ListingClassification(offer=True, item=normalized, condition=condition)
