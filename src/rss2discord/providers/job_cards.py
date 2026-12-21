"""Card formatting shared by job board providers."""

from __future__ import annotations

from datetime import date

from rss2discord.models import SourceMetric


def salary_text(
    minimum: int | None,
    maximum: int | None,
    currency: str | None,
) -> str | None:
    """Format a salary range, treating zero as not stated."""
    low = minimum or None
    high = maximum or None
    unit = f" {currency.upper()}" if currency else ""
    if low is not None and high is not None:
        amount = f"{low:,}" if low == high else f"{low:,}-{high:,}"
        return f"{amount}{unit}"
    if low is not None:
        return f"From {low:,}{unit}"
    if high is not None:
        return f"Up to {high:,}{unit}"
    return None


def job_metrics(
    *,
    company: str | None,
    location: str | None,
    salary: str | None,
    deadline: date | None,
    role: str | None = None,
) -> tuple[SourceMetric, ...]:
    """Return the metrics a job card shows, omitting unknown values."""
    values = (
        ("Company", company),
        ("Location", location),
        ("Role", role),
        ("Salary", salary),
        ("Apply by", deadline.isoformat() if deadline is not None else None),
    )
    return tuple(SourceMetric(label, value) for label, value in values if value)
