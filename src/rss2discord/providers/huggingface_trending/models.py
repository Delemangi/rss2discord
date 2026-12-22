"""Models listed by the Hugging Face Hub API."""

from __future__ import annotations

from typing import Final

from pydantic import BaseModel, ConfigDict, Field

_REPACKAGED_RELATIONS: Final = (
    "base_model:quantized:",
    "base_model:adapter:",
    "base_model:merge:",
)
_FINETUNE_RELATION: Final = "base_model:finetune:"


class TrendingModel(BaseModel):
    model_config = ConfigDict(extra="ignore", frozen=True)

    id: str = Field(
        max_length=200,
        pattern=r"^[A-Za-z0-9][A-Za-z0-9._-]*/[A-Za-z0-9._-]+$",
    )
    likes: int = Field(ge=0)
    downloads: int = Field(ge=0)
    task: str | None = Field(default=None, alias="pipeline_tag", max_length=100)
    tags: tuple[str, ...] = ()
    # False, or how access is approved: "auto" or "manual".
    gated: bool | str = False

    @property
    def owner(self) -> str:
        return self.id.partition("/")[0]

    @property
    def license(self) -> str | None:
        return self._tag_value("license:")

    @property
    def finetuned_from(self) -> str | None:
        return self._tag_value(_FINETUNE_RELATION)

    @property
    def is_repackaged(self) -> bool:
        """Whether this only converts, adapts, or merges other models."""
        return any(tag.startswith(_REPACKAGED_RELATIONS) for tag in self.tags) or (
            self.finetuned_from is not None and "gguf" in self.tags
        )

    def _tag_value(self, prefix: str) -> str | None:
        return next(
            (tag.removeprefix(prefix) for tag in self.tags if tag.startswith(prefix)),
            None,
        )
