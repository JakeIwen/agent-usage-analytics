"""Context growth report: how large requests get, thinking kept in context, and cache misses."""
from __future__ import annotations

import datetime
from collections import defaultdict
from dataclasses import dataclass
from typing import Dict, Optional, Sequence, Tuple

from usage_analytics.context_carry import CarryIndex
from usage_analytics.model_names import is_gateway_model
from usage_analytics.reports.context import ReportContext
from usage_analytics.request_turns import Session, Turn, counted_turns
from usage_analytics.text_report import percent, section, table, tokens
from usage_analytics.usage_groups import UsageGroup, usage_group

BANDS: Tuple[Tuple[int, Optional[int], str], ...] = (
    (0, 100_000, "under 100K"),
    (100_000, 200_000, "100-200K"),
    (200_000, 400_000, "200-400K"),
    (400_000, 700_000, "400-700K"),
    (700_000, None, "over 700K"),
)
# A request counts as a cache miss when it follows one at least this large and reads back
# less than half of it from cache.
MISS_MIN_PREVIOUS_CONTEXT = 40_000
MISS_MAX_CACHED_SHARE = 0.5
CACHE_LIFETIME_SECONDS = 3600
SHORT_CACHE_LIFETIME_SECONDS = 300

MISS_MODEL_SWITCH = "model switched"
MISS_IDLE_OVER_LIFETIME = "idle over 1 hour"
MISS_IDLE_MINUTES = "idle 5-60 minutes"
MISS_NO_IDLE = "idle under 5 minutes"


@dataclass
class Share:
    requests: int = 0
    input_side: int = 0


@dataclass
class ThinkingTotal:
    input_side: int = 0
    output: int = 0
    thinking: int = 0
    thinking_reread: int = 0  # thinking tokens summed over every later request that re-read them


def band_label(context_tokens: int) -> str:
    for low, high, label in BANDS:
        if context_tokens >= low and (high is None or context_tokens < high):
            return label
    return BANDS[-1][2]


def context_bands(sessions: Sequence[Session]) -> Dict[UsageGroup, Dict[str, Share]]:
    bands: Dict[UsageGroup, Dict[str, Share]] = defaultdict(lambda: defaultdict(Share))
    for session, turn in counted_turns(sessions):
        share = bands[usage_group(session.is_subagent, turn.model)][band_label(turn.usage.context)]
        share.requests += 1
        share.input_side += turn.usage.context
    return {group: dict(by_band) for group, by_band in bands.items()}


def thinking_totals(sessions: Sequence[Session]) -> Dict[UsageGroup, ThinkingTotal]:
    totals: Dict[UsageGroup, ThinkingTotal] = defaultdict(ThinkingTotal)
    for session in sessions:
        carry = CarryIndex(session)
        for index, turn in enumerate(session.turns):
            total = totals[usage_group(session.is_subagent, turn.model)]
            # Uncounted turns included: counted requests re-read their thinking too.
            total.thinking_reread += turn.usage.thinking * carry.output_requests(index)
            if turn.counted:
                total.input_side += turn.usage.context
                total.output += turn.usage.output
                total.thinking += turn.usage.thinking
    return dict(totals)


def _seconds_between(earlier: str, later: str) -> float:
    def parse(timestamp: str) -> datetime.datetime:
        return datetime.datetime.fromisoformat(timestamp.replace("Z", "+00:00"))

    return (parse(later) - parse(earlier)).total_seconds()


def _miss_reason(previous: Turn, turn: Turn) -> str:
    if previous.model != turn.model:
        return MISS_MODEL_SWITCH
    idle = _seconds_between(previous.timestamp, turn.timestamp)
    if idle > CACHE_LIFETIME_SECONDS:
        return MISS_IDLE_OVER_LIFETIME
    return MISS_IDLE_MINUTES if idle > SHORT_CACHE_LIFETIME_SECONDS else MISS_NO_IDLE


def cache_misses(sessions: Sequence[Session]) -> Dict[UsageGroup, Dict[str, Share]]:
    """Claude requests that had to resend a large context uncached, by likely cause.

    `Share.input_side` holds the tokens resent (cache writes plus uncached input).
    """
    misses: Dict[UsageGroup, Dict[str, Share]] = defaultdict(lambda: defaultdict(Share))
    for session in sessions:
        previous: Optional[Turn] = None
        for turn in session.turns:
            is_miss = (
                previous is not None
                and turn.counted
                and not is_gateway_model(turn.model)
                and previous.usage.context > MISS_MIN_PREVIOUS_CONTEXT
                and turn.usage.cache_read < MISS_MAX_CACHED_SHARE * previous.usage.context
            )
            if is_miss:
                share = misses[usage_group(session.is_subagent, turn.model)][_miss_reason(previous, turn)]
                share.requests += 1
                share.input_side += turn.usage.cache_write + turn.usage.input
            previous = turn
    return {group: dict(by_reason) for group, by_reason in misses.items()}


def _bands_table(bands: Dict[UsageGroup, Dict[str, Share]]) -> str:
    rows = []
    for group in UsageGroup:
        by_band = bands.get(group)
        if not by_band:
            continue
        requests = sum(share.requests for share in by_band.values())
        input_side = sum(share.input_side for share in by_band.values())
        cells = []
        for _, _, label in BANDS:
            share = by_band.get(label, Share())
            cells.append(f"{percent(share.requests, requests)} / {percent(share.input_side, input_side)}")
        rows.append([group.value] + cells)
    return table(["share of requests / of input"] + [label for _, _, label in BANDS], rows)


def _thinking_table(totals: Dict[UsageGroup, ThinkingTotal]) -> str:
    rows = [
        [group.value, tokens(total.output), percent(total.thinking, total.output),
         tokens(total.thinking_reread), percent(total.thinking_reread, total.input_side)]
        for group, total in totals.items()
        if total.output
    ]
    return table(["group", "output", "thinking share", "thinking re-read", "of input"], rows)


def _misses_table(misses: Dict[UsageGroup, Dict[str, Share]], cache_writes: Dict[UsageGroup, int]) -> str:
    rows = [
        [f"{group.value}: {reason}", share.requests, tokens(share.input_side),
         percent(share.input_side, cache_writes.get(group, 0))]
        for group, by_reason in misses.items()
        for reason, share in sorted(by_reason.items(), key=lambda entry: -entry[1].input_side)
    ]
    return table(["cache miss", "requests", "tokens resent", "of group cache writes"], rows)


def render(context: ReportContext) -> str:
    sessions = context.sessions
    cache_writes: Dict[UsageGroup, int] = defaultdict(int)
    for session, turn in counted_turns(sessions):
        cache_writes[usage_group(session.is_subagent, turn.model)] += turn.usage.cache_write
    return section(
        "Context growth",
        _bands_table(context_bands(sessions)),
        "",
        "Thinking stays in context, so each thinking token is re-read by every later request.\n",
        _thinking_table(thinking_totals(sessions)),
        "",
        _misses_table(cache_misses(sessions), cache_writes),
    )
