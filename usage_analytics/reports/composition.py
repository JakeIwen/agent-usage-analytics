"""Composition report: what the input tokens were made of, by source."""
from __future__ import annotations

from collections import Counter, defaultdict
from dataclasses import dataclass, field
from typing import Dict, Iterable, Sequence, Set

from usage_analytics.context_carry import CarryIndex
from usage_analytics.context_sources import Source, classify
from usage_analytics.reports.context import ReportContext
from usage_analytics.request_turns import Session
from usage_analytics.text_report import percent, section, table, tokens
from usage_analytics.token_rates import chars_per_token
from usage_analytics.usage_groups import UsageGroup, usage_group

REMAINDER_LABEL = "tool definitions and anything unmeasured"


@dataclass
class Composition:
    requests: int = 0
    input_side: int = 0
    # Tokens per source summed over every request that included them.
    reread: Counter = field(default_factory=Counter)
    # Tokens per source counted once, for content first sent with a counted request.
    added: Counter = field(default_factory=Counter)
    # Tokens per source counted once, for content any counted request included: `added`, plus what
    # was already in context when the date range began.
    carried: Counter = field(default_factory=Counter)

    @property
    def remainder(self) -> float:
        """Input not explained by measured content: mostly the fixed tool definitions."""
        return self.input_side - sum(self.reread.values())


def composition(sessions: Sequence[Session]) -> Dict[UsageGroup, Composition]:
    result: Dict[UsageGroup, Composition] = defaultdict(Composition)
    carried_requests: Set[str] = set()  # resumed copies of a request hold the same content
    for session in sessions:
        carry = CarryIndex(session)
        for index, turn in enumerate(session.turns):
            if not carry.item_requests(index):
                continue
            part = result[usage_group(session.is_subagent, turn.model)]
            once = []
            if turn.request_id not in carried_requests:
                carried_requests.add(turn.request_id)
                once.append(part.carried)
            if turn.counted:
                part.requests += 1
                part.input_side += turn.usage.context
                once.append(part.added)
            # Uncounted turns included: `carry` charges only the counted requests that re-read them.
            part.reread[Source.ASSISTANT_OUTPUT] += turn.usage.output * carry.output_requests(index)
            for total in once:
                total[Source.ASSISTANT_OUTPUT] += turn.usage.output
            for item in turn.added:
                for source, chars in classify(item):
                    part.reread[source] += carry.item_tokens(index, chars)
                    for total in once:
                        total[source] += chars / chars_per_token(turn.model)
    return dict(result)


def combined(parts: Iterable[Composition]) -> Composition:
    total = Composition()
    for part in parts:
        total.requests += part.requests
        total.input_side += part.input_side
        total.reread.update(part.reread)
        total.added.update(part.added)
        total.carried.update(part.carried)
    return total


def _composition_table(part: Composition) -> str:
    rows = []
    for source, reread in sorted(part.reread.items(), key=lambda entry: -entry[1]):
        if reread <= 0:
            continue
        carried = part.carried[source]
        rows.append([
            source.value, tokens(reread), percent(reread, part.input_side), tokens(part.added[source]),
            f"{reread / carried:.0f}x" if carried else "",
        ])
    rows.append([REMAINDER_LABEL, tokens(part.remainder), percent(part.remainder, part.input_side), "", ""])
    return table(["source", "input tokens", "share", "added once", "re-read"], rows)


def _heading(name: str, part: Composition) -> str:
    average = part.input_side / part.requests if part.requests else 0
    return f"{name}: {part.requests} requests, {tokens(part.input_side)} input, {tokens(average)} per request"


def render(context: ReportContext) -> str:
    parts = composition(context.sessions)
    blocks = [
        "Shares are estimates: text sizes are converted to tokens at calibrated rates.\n",
        _heading("All groups", combined(parts.values())),
        _composition_table(combined(parts.values())),
    ]
    for group in UsageGroup:
        if group in parts and parts[group].requests:
            blocks += ["", _heading(group.value, parts[group]), _composition_table(parts[group])]
    return section("Composition", *blocks)
