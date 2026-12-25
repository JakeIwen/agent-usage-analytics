"""Totals report: input and output tokens by group, week, project, session and subagent run."""
from __future__ import annotations

from collections import Counter, defaultdict
from dataclasses import dataclass
from typing import Dict, List, Sequence, Tuple

from usage_analytics.data_paths import project_label
from usage_analytics.date_buckets import NO_DATE, utc_day, week_start
from usage_analytics.model_names import model_family
from usage_analytics.reports.context import ReportContext
from usage_analytics.request_turns import Session, counted_turns
from usage_analytics.text_report import percent, section, table, tokens
from usage_analytics.usage_groups import UsageGroup, usage_group

LARGEST_SESSIONS_SHOWN = 8
PROJECTS_SHOWN = 10
LABEL_WIDTH = 44


@dataclass
class GroupTotal:
    requests: int = 0
    input_side: int = 0  # everything sent to the model, summed over requests
    cache_read: int = 0
    cache_write: int = 0
    output: int = 0
    thinking: int = 0


@dataclass
class SessionSize:
    session: str
    project: str
    first_day: str
    last_day: str
    requests: int
    input_side: int
    peak_context: int


@dataclass
class RunTotal:
    runs: int = 0
    requests: int = 0
    input_side: int = 0


def group_totals(sessions: Sequence[Session]) -> Dict[UsageGroup, GroupTotal]:
    totals: Dict[UsageGroup, GroupTotal] = defaultdict(GroupTotal)
    for session, turn in counted_turns(sessions):
        total = totals[usage_group(session.is_subagent, turn.model)]
        total.requests += 1
        total.input_side += turn.usage.context
        total.cache_read += turn.usage.cache_read
        total.cache_write += turn.usage.cache_write
        total.output += turn.usage.output
        total.thinking += turn.usage.thinking
    return dict(totals)


def weekly_input(sessions: Sequence[Session]) -> Dict[str, Counter]:
    weeks: Dict[str, Counter] = defaultdict(Counter)
    for session, turn in counted_turns(sessions):
        weeks[week_start(turn.timestamp)][usage_group(session.is_subagent, turn.model)] += turn.usage.context
    return dict(weeks)


def project_input(sessions: Sequence[Session]) -> Dict[str, Counter]:
    projects: Dict[str, Counter] = defaultdict(Counter)
    for session, turn in counted_turns(sessions):
        group = usage_group(session.is_subagent, turn.model)
        projects[project_label(session.transcript.project)][group] += turn.usage.context
    return dict(projects)


def largest_main_sessions(sessions: Sequence[Session], limit: int = LARGEST_SESSIONS_SHOWN) -> List[SessionSize]:
    sizes = []
    for session in sessions:
        turns = [turn for turn in session.turns if turn.counted]
        if session.is_subagent or not turns:
            continue
        sizes.append(
            SessionSize(
                session=session.transcript.session[:8],
                project=project_label(session.transcript.project),
                first_day=utc_day(turns[0].timestamp) or NO_DATE,
                last_day=utc_day(turns[-1].timestamp) or NO_DATE,
                requests=len(turns),
                input_side=sum(turn.usage.context for turn in turns),
                peak_context=max(turn.usage.context for turn in turns),
            )
        )
    return sorted(sizes, key=lambda size: -size.input_side)[:limit]


def subagent_runs(sessions: Sequence[Session]) -> Dict[Tuple[str, str], RunTotal]:
    """Keyed by (how it was started, model family of its first request)."""
    runs: Dict[Tuple[str, str], RunTotal] = defaultdict(RunTotal)
    for session in sessions:
        turns = [turn for turn in session.turns if turn.counted]
        if not session.is_subagent or not turns:
            continue
        kind = "workflow agent" if session.transcript.is_workflow else "subagent"
        run = runs[(kind, model_family(turns[0].model))]
        run.runs += 1
        run.requests += len(turns)
        run.input_side += sum(turn.usage.context for turn in turns)
    return dict(runs)


def _groups_table(totals: Dict[UsageGroup, GroupTotal]) -> str:
    rows = []
    for group in UsageGroup:
        total = totals.get(group)
        if total is None:
            continue
        rows.append([
            group.value, total.requests, tokens(total.input_side), percent(total.cache_read, total.input_side),
            tokens(total.cache_write), tokens(total.output), percent(total.thinking, total.output),
            tokens(total.input_side / total.requests),
        ])
    headers = ["group", "requests", "input", "from cache", "cache writes", "output", "thinking", "avg context"]
    return table(headers, rows)


def _by_group_table(label: str, buckets: Dict[str, Counter], keys: Sequence[str]) -> str:
    groups = [group for group in UsageGroup if any(buckets[key][group] for key in keys)]
    rows = [[key[:LABEL_WIDTH]] + [tokens(buckets[key][group]) for group in groups] for key in keys]
    return table([label] + [group.value for group in groups], rows)


def _sessions_table(sizes: Sequence[SessionSize], main_total: int) -> str:
    rows = [
        [f"{size.session} {size.project}", f"{size.first_day}..{size.last_day}", size.requests,
         tokens(size.input_side), percent(size.input_side, main_total), tokens(size.peak_context)]
        for size in sizes
    ]
    return table(["main session", "dates", "requests", "input", "of main input", "peak context"], rows)


def _runs_table(runs: Dict[Tuple[str, str], RunTotal]) -> str:
    rows = [
        [f"{kind}, {family}", run.runs, tokens(run.input_side), tokens(run.input_side / run.runs),
         f"{run.requests / run.runs:.0f}"]
        for (kind, family), run in sorted(runs.items(), key=lambda entry: -entry[1].input_side)
    ]
    return table(["run type", "runs", "input", "input per run", "requests per run"], rows)


def render(context: ReportContext) -> str:
    sessions = context.sessions
    totals = group_totals(sessions)
    weeks = weekly_input(sessions)
    projects = project_input(sessions)
    by_size = sorted(projects, key=lambda name: -sum(projects[name].values()))[:PROJECTS_SHOWN]
    main_total = sum(total.input_side for group, total in totals.items() if group == UsageGroup.CLAUDE_MAIN)
    return section(
        "Totals",
        "Input is everything sent to a model, summed over every request.\n",
        _groups_table(totals),
        "",
        _by_group_table("week starting", weeks, sorted(weeks)),
        "",
        _by_group_table("project", projects, by_size),
        "",
        _sessions_table(largest_main_sessions(sessions), main_total),
        "",
        _runs_table(subagent_runs(sessions)),
    )
