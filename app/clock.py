"""The current date and time, in one place so tests can replace them."""

from datetime import UTC, date, datetime


def now() -> str:
    """Current UTC time as an ISO 8601 string."""
    return datetime.now(UTC).isoformat()


def today() -> date:
    """Today's date in UTC."""
    return datetime.now(UTC).date()
