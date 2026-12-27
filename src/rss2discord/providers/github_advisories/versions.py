"""Compare the version of an app you run with an advisory's version ranges."""

from __future__ import annotations

import logging
import os
import re
import time
from collections.abc import Iterable
from pathlib import Path
from typing import Final

from pydantic import TypeAdapter, ValidationError

from rss2discord.providers.github_advisories.bounds import (
    INSTALLED_VERSIONS_PATH_ENV,
    MAX_INSTALLED_VERSIONS_AGE_SECONDS,
)
from rss2discord.providers.github_advisories.models import AffectedPackage

logger = logging.getLogger(__name__)

# A release sorts after its own pre-releases, which are not told apart.
type Version = tuple[tuple[int, ...], bool]

_INSTALLED: Final[TypeAdapter[dict[str, str]]] = TypeAdapter(dict[str, str])
_VERSION_RE: Final = re.compile(r"v?(\d+(?:\.\d+)*)(-[a-z][a-z0-9.]*)?", re.ASCII)
_CLAUSE_RE: Final = re.compile(r"(<=|>=|≥|≤|<|>|=)?\s*([^\s,<>=≤≥]+)")
_AT_LEAST: Final = frozenset({"", ">=", "≥"})


def installed_version(repository: str) -> str | None:
    """Read the version of one repository's app from the optional versions file."""
    location = os.environ.get(INSTALLED_VERSIONS_PATH_ENV, "").strip()
    if not location:
        return None
    path = Path(location)
    try:
        age = time.time() - path.stat().st_mtime
        versions = _INSTALLED.validate_json(path.read_bytes())
    except (OSError, ValidationError) as error:
        logger.warning("Cannot read installed versions: %s", type(error).__name__)
        return None
    if age > MAX_INSTALLED_VERSIONS_AGE_SECONDS:
        logger.warning("Installed versions are out of date; leaving them out")
        return None
    return versions.get(repository)


def describe_installed(installed: str, packages: Iterable[AffectedPackage]) -> str:
    """Add whether a version is affected, only when the advisory makes it clear."""
    version = _parse(installed)
    if version is None or not version[1]:
        return installed
    verdicts = {_is_affected(version, package) for package in packages}
    if True in verdicts:
        return f"{installed} (affected)"
    return f"{installed} (already fixed)" if False in verdicts else installed


def _is_affected(version: Version, package: AffectedPackage) -> bool | None:
    fixes = _fixes(package.patched_versions or "")
    if fixes and version >= max(fixes):
        # Some projects number a component separately from the app, so only a
        # fix in the same major version says anything about the app.
        return False if max(fixes)[0][:1] == version[0][:1] else None
    return True if _contains(package.vulnerable_version_range or "", version) else None


def _fixes(text: str) -> list[Version]:
    fixes = [
        _parse(name) if operator in _AT_LEAST else None
        for operator, name in _CLAUSE_RE.findall(text)
    ]
    known = [fix for fix in fixes if fix is not None]
    return known if len(known) == len(fixes) else []


def _contains(text: str, version: Version) -> bool:
    """Check one range; text listing several versions or ranges never matches."""
    lower = upper = 0
    for operator, name in _CLAUSE_RE.findall(text):
        bound = _parse(name)
        if bound is None:
            return False
        match operator:
            case "<":
                matches = version < bound
            case "<=" | "≤":
                matches = version <= bound
            case ">":
                matches = version > bound
            case ">=" | "≥":
                matches = version >= bound
            case _:
                matches = version == bound
        if not matches:
            return False
        lower += operator not in {"<", "<=", "≤"}
        upper += operator not in {">", ">=", "≥"}
    return max(lower, upper) == 1


def _parse(text: str) -> Version | None:
    match = _VERSION_RE.fullmatch(text.strip().lower())
    if match is None:
        return None
    numbers = [int(number) for number in match[1].split(".")]
    while len(numbers) > 1 and numbers[-1] == 0:
        numbers.pop()
    return tuple(numbers), match[2] is None
