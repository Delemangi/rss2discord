"""Validate product lists without letting one malformed product fail them all."""

from __future__ import annotations

import logging
from collections.abc import Iterable
from typing import Annotated, Final

from pydantic import (
    AfterValidator,
    BaseModel,
    ValidationError,
    ValidatorFunctionWrapHandler,
    WrapValidator,
)

# At most one in this many items of a page may be malformed and skipped. More
# means the source changed, which has to fail the scan instead of hiding items.
MALFORMED_ITEM_SHARE: Final = 10
_ID_KEYS: Final = ("id", "Id", "uid", "productId")
_MAX_LOGGED_ID_LENGTH: Final = 64

logger = logging.getLogger(__name__)


def _item_or_none(value: object, handler: ValidatorFunctionWrapHandler) -> object:
    try:
        return handler(value)
    except ValidationError as error:
        # An item that is not an object at all has an empty location.
        fields = {str(field) for item in error.errors() for field in item["loc"][:1]}
        logger.warning(
            "Skipped malformed product %s (invalid: %s)",
            _logged_id(value),
            ", ".join(sorted(fields)) or "product",
        )
        return None


def _logged_id(value: object) -> str:
    if isinstance(value, dict):
        for key in _ID_KEYS:
            if key in value:
                return repr(value[key])[:_MAX_LOGGED_ID_LENGTH]
    return "without an ID"


def _require_mostly_valid[ItemT](
    items: tuple[ItemT | None, ...],
) -> tuple[ItemT | None, ...]:
    malformed = malformed_count(items)
    allowed = max(1, len(items) // MALFORMED_ITEM_SHARE)
    if malformed > allowed or (malformed and malformed == len(items)):
        msg = "too many malformed items"
        raise ValueError(msg)
    return items


# A malformed item stays in place as None, so page sizes can still be checked.
type TolerantItems[ItemT: BaseModel] = Annotated[
    tuple[Annotated[ItemT | None, WrapValidator(_item_or_none)], ...],
    AfterValidator(_require_mostly_valid),
]


def valid_items[ItemT](items: Iterable[ItemT | None]) -> tuple[ItemT, ...]:
    """Return the items that passed validation, in source order."""
    return tuple(item for item in items if item is not None)


def malformed_count(items: Iterable[object | None]) -> int:
    """Return how many items were skipped as malformed."""
    return sum(item is None for item in items)
