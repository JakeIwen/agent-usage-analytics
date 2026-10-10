"""Buckets ISO timestamps into weeks and months for the time-series tables."""
from __future__ import annotations

import datetime


def week_start(timestamp: str) -> str:
    """Monday of the week containing an ISO timestamp, as YYYY-MM-DD."""
    day = datetime.date.fromisoformat(timestamp[:10])
    return (day - datetime.timedelta(days=day.weekday())).isoformat()


def month_of(timestamp: str) -> str:
    return timestamp[:7]
