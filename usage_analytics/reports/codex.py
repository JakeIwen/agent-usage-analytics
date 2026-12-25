"""Codex report: totals, cache rate, starting request size and weekly-limit readings from Codex's own logs."""
from __future__ import annotations

import glob
import os
import statistics
from collections import defaultdict
from dataclasses import dataclass
from typing import Dict, Iterator, List, Optional, Sequence, Tuple

from usage_analytics.date_buckets import month_of, utc_day, week_start
from usage_analytics.reports.codex_forks import TOKEN_FIELDS, CodexRollout, RolloutLineage, read_rollout_data
from usage_analytics.reports.context import ReportContext
from usage_analytics.request_turns import DateWindow
from usage_analytics.text_report import percent, section, table, tokens

LIMIT_DAYS_SHOWN = 21


@dataclass
class CodexSession:
    """One rollout's usage inside the date range."""

    day: str  # of its first usage in the range
    first_request_input: int  # 0 when the first request was before the range
    input: int = 0  # includes cached input
    cached_input: int = 0
    output: int = 0
    reasoning: int = 0


@dataclass
class WeekTotal:
    sessions: int = 0
    input: int = 0
    cached_input: int = 0
    output: int = 0


def _last_request(total: Dict[str, int], last: Dict[str, int]) -> Dict[str, int]:
    """What a snapshot adds when the counter before it is unknown or higher: its own last request."""
    # A counter that started from zero for this request holds exactly that request, in full.
    restarted = all(last[key] == total.get(key) for key in TOKEN_FIELDS if key in last)
    source = total if restarted else last
    added = {key: source.get(key) or 0 for key in TOKEN_FIELDS}
    # A log line can leave fields out; a part never exceeds its whole.
    added["cached_input_tokens"] = min(added["cached_input_tokens"], added["input_tokens"])
    added["reasoning_output_tokens"] = min(added["reasoning_output_tokens"], added["output_tokens"])
    return added


def _usage_added(total: Dict[str, int], previous: Dict[str, int], last: Dict[str, int]) -> Dict[str, int]:
    """What one snapshot of the cumulative counters adds to the one before it."""
    added = {key: (total.get(key) or 0) - (previous.get(key) or 0) for key in TOKEN_FIELDS}
    # Codex restarts its counters inside a session, and sometimes only steps them back.
    return added if min(added.values()) >= 0 else _last_request(total, last)


def _opening_usage(total: Dict[str, int], last: Dict[str, int]) -> Dict[str, int]:
    """What the first snapshot of a rollout that continues another one adds.

    The rest of its total is the other rollout's usage, and is counted there. Without the size of
    the last request the two cannot be told apart, so the snapshot only sets the starting counter.
    """
    if last.get("input_tokens") is None:
        return dict.fromkeys(TOKEN_FIELDS, 0)
    return _last_request(total, last)


def _own_usage(rollout: CodexRollout, skipped: int) -> Iterator[Tuple[str, Dict[str, int], int]]:
    """(timestamp, tokens added, request input) per usage event, past the first `skipped` events.

    An opening of unknown size adds nothing but is still yielded, as the rollout's first request.
    """
    previous: Dict[str, int] = {}  # empty while the counter's starting point is unknown
    for index, event in enumerate(rollout.events):
        info = event.get("info") or {}
        total = info.get("total_token_usage") or {}
        last = info.get("last_token_usage") or {}
        if index < skipped:
            # A replay ends at the counter this rollout starts from, if its last request recorded one.
            if total or last:
                previous = total
            continue
        if not total or total == previous:
            continue
        if rollout.continues_history and not previous:
            added = _opening_usage(total, last)
        else:
            added = _usage_added(total, previous, last)
        unknown_size = rollout.continues_history and not previous and last.get("input_tokens") is None
        if unknown_size or any(added.values()):
            yield event["timestamp"], added, last.get("input_tokens") or added["input_tokens"]
        previous = total


def _session_in_window(rollout: CodexRollout, skipped: int, window: DateWindow) -> Optional[CodexSession]:
    session: Optional[CodexSession] = None
    is_first = True
    for timestamp, added, request_input in _own_usage(rollout, skipped):
        if any(added.values()) and window.contains(timestamp):
            if session is None:
                session = CodexSession(day=utc_day(timestamp), first_request_input=request_input if is_first else 0)
            session.input += added["input_tokens"]
            session.cached_input += added["cached_input_tokens"]
            session.output += added["output_tokens"]
            session.reasoning += added["reasoning_output_tokens"]
        is_first = False
    return session


def _limit_readings(rollout: CodexRollout, skipped: int, window: DateWindow) -> Iterator[Tuple[str, float]]:
    # Replayed events carry the parent's old readings under the fork's timestamp.
    for event in rollout.events[skipped:]:
        used = ((event.get("rate_limits") or {}).get("primary") or {}).get("used_percent")
        day = utc_day(event["timestamp"])
        if used is not None and day and window.contains(day):
            yield day, used


def read_sessions(sessions_root: str, window: DateWindow) -> Tuple[List[CodexSession], Dict[str, float]]:
    sessions: List[CodexSession] = []
    limits: Dict[str, float] = {}
    paths = sorted(glob.glob(os.path.join(sessions_root, "**", "*.jsonl"), recursive=True))
    rollouts = [read_rollout_data(path) for path in paths]
    lineage = RolloutLineage(rollouts)
    for rollout in rollouts:
        skipped = lineage.replay_end(rollout)
        session = _session_in_window(rollout, skipped, window)
        if session is not None:
            sessions.append(session)
        for day, used in _limit_readings(rollout, skipped, window):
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
