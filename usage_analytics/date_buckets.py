"""Reads log timestamps as UTC and buckets them into days, weeks and months."""
from __future__ import annotations

import datetime
import re
from typing import Any, Optional

NO_DATE = "(no date)"
# datetime.fromisoformat on Python 3.9 rejects "Z", offsets without a colon and most fraction lengths.
_TIMESTAMP = re.compile(
    r"(\d{4}-\d\d-\d\d)(?:[T ](\d\d:\d\d:\d\d)(?:\.(\d+))?(?:Z|([+-]\d\d):?(\d\d))?)?$"
)


def parse_utc(timestamp: Any) -> Optional[datetime.datetime]:
    """An ISO timestamp in UTC, or None if it is missing or unreadable. No offset means UTC."""
    match = _TIMESTAMP.match(timestamp) if isinstance(timestamp, str) else None  # logs are untyped JSON
    if match is None:
        return None
    day, time, fraction, hours, minutes = match.groups()
    micros = (fraction or "")[:6].ljust(6, "0")
    offset = f"{hours}:{minutes}" if hours else "+00:00"
    try:
        parsed = datetime.datetime.fromisoformat(f"{day}T{time or '00:00:00'}.{micros}{offset}")
        return parsed.astimezone(datetime.timezone.utc)
    except (ValueError, OverflowError):
        return None


def utc_text(timestamp: str) -> str:
    """The timestamp as sortable ISO text in UTC, or "" if it is missing or unreadable."""
    moment = parse_utc(timestamp)
    return moment.strftime("%Y-%m-%dT%H:%M:%S.%f") if moment else ""


def utc_day(timestamp: str) -> str:
    """YYYY-MM-DD, or "" for a missing or unreadable timestamp."""
    return utc_text(timestamp)[:10]


def week_start(timestamp: str) -> str:
    """Monday of the UTC week containing an ISO timestamp, as YYYY-MM-DD."""
    moment = parse_utc(timestamp)
    if moment is None:
        return NO_DATE
    return (moment.date() - datetime.timedelta(days=moment.weekday())).isoformat()


def month_of(timestamp: str) -> str:
    return utc_day(timestamp)[:7] or NO_DATE
