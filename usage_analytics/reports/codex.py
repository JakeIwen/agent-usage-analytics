"""Codex report: totals, cache rate, starting request size and weekly-limit readings from Codex's own logs."""
from __future__ import annotations

import glob
import json
import os
import statistics
from collections import defaultdict
from dataclasses import dataclass
from typing import Any, Dict, List, Optional, Sequence, Tuple

from usage_analytics.date_buckets import month_of, week_start
from usage_analytics.reports.context import ReportContext
from usage_analytics.request_turns import DateWindow
from usage_analytics.text_report import percent, section, table, tokens

# Rollout files are large; only lines carrying usage are worth parsing.
TOKEN_COUNT_MARKER = '"token_count"'
LIMIT_DAYS_SHOWN = 21


@dataclass
class CodexSession:
    day: str
    first_request_input: int
    input: int  # includes cached input
    cached_input: int
    output: int
    reasoning: int


@dataclass
class WeekTotal:
    sessions: int = 0
    input: int = 0
    cached_input: int = 0
    output: int = 0


def _usage_events(path: str) -> List[Dict[str, Any]]:
    events = []
    with open(path, errors="replace") as handle:
        for line in handle:
            if TOKEN_COUNT_MARKER not in line:
                continue
            try:
                entry = json.loads(line)
            except ValueError:
                continue
            payload = entry.get("payload") or entry
            if isinstance(payload, dict):
                events.append({"timestamp": entry.get("timestamp") or "", **payload})
    return events


def read_rollout(path: str) -> Tuple[Optional[CodexSession], Dict[str, float]]:
    """A rollout's cumulative usage, and the highest weekly-limit reading seen on each day."""
    first_input = 0
    totals: Dict[str, int] = {}
    day = ""
    limits: Dict[str, float] = {}
    for event in _usage_events(path):
        info = event.get("info") or {}
        if info.get("total_token_usage"):
            totals = info["total_token_usage"]
            day = day or event["timestamp"][:10]
            first_input = first_input or (info.get("last_token_usage") or {}).get("input_tokens") or 0
        used = ((event.get("rate_limits") or {}).get("primary") or {}).get("used_percent")
        if used is not None and event["timestamp"]:
            reading_day = event["timestamp"][:10]
            limits[reading_day] = max(limits.get(reading_day, 0.0), used)
    if not totals:
        return None, limits
    session = CodexSession(
        day=day,
        first_request_input=first_input,
        input=totals.get("input_tokens") or 0,
        cached_input=totals.get("cached_input_tokens") or 0,
        output=totals.get("output_tokens") or 0,
        reasoning=totals.get("reasoning_output_tokens") or 0,
    )
    return session, limits


def read_sessions(sessions_root: str, window: DateWindow) -> Tuple[List[CodexSession], Dict[str, float]]:
    sessions: List[CodexSession] = []
    limits: Dict[str, float] = {}
    for path in sorted(glob.glob(os.path.join(sessions_root, "**", "*.jsonl"), recursive=True)):
        session, readings = read_rollout(path)
        if session is not None and window.contains(session.day):
            sessions.append(session)
        for day, used in readings.items():
            if window.contains(day):
                limits[day] = max(limits.get(day, 0.0), used)
    return sessions, limits


def weekly_totals(sessions: Sequence[CodexSession]) -> Dict[str, WeekTotal]:
    weeks: Dict[str, WeekTotal] = defaultdict(WeekTotal)
    for session in sessions:
        week = weeks[week_start(session.day)]
        week.sessions += 1
        week.input += session.input
        week.cached_input += session.cached_input
        week.output += session.output
    return dict(weeks)


def first_request_medians(sessions: Sequence[CodexSession]) -> Dict[str, float]:
    """Median input tokens of each session's first request, by month: the fixed starting cost."""
    by_month: Dict[str, List[int]] = defaultdict(list)
    for session in sessions:
        if session.first_request_input:
            by_month[month_of(session.day)].append(session.first_request_input)
    return {month: statistics.median(values) for month, values in by_month.items()}


def render(context: ReportContext) -> str:
    sessions, limits = read_sessions(context.codex_sessions, context.window)
    total_input = sum(session.input for session in sessions)
    weeks = weekly_totals(sessions)
    week_rows = [
        [week, total.sessions, tokens(total.input), percent(total.cached_input, total.input), tokens(total.output)]
        for week, total in sorted(weeks.items())
    ]
    medians = first_request_medians(sessions)
    return section(
        "Codex",
        f"Sessions with usage: {len(sessions)}",
        f"Input: {tokens(total_input)}, from cache: "
        f"{percent(sum(session.cached_input for session in sessions), total_input)}",
        f"Output: {tokens(sum(session.output for session in sessions))}, of which reasoning "
        f"{tokens(sum(session.reasoning for session in sessions))}",
        "",
        table(["week starting", "sessions", "input", "from cache", "output"], week_rows),
        "",
        table(["month", "median first-request input"],
              [[month, tokens(medians[month])] for month in sorted(medians)]),
        "",
        table(["day", "highest weekly-limit reading"],
              [[day, f"{limits[day]:.0f}%"] for day in sorted(limits)[-LIMIT_DAYS_SHOWN:]]),
    )
