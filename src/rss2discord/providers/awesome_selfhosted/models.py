"""Applications listed by Awesome-Selfhosted."""

from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class SelfHostedApp:
    name: str
    url: str
    category: str
    description: str
    license: str
    platform: str
    source_url: str | None
    # The list marks apps that rely on a proprietary service.
    needs_proprietary_service: bool
