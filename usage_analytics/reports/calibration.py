"""Calibration report: measures characters per token from the transcripts, to check token_rates."""
from __future__ import annotations

from collections import Counter, defaultdict
from dataclasses import dataclass
from typing import Dict, Sequence, Tuple

from usage_analytics.model_names import is_gateway_model, model_family
from usage_analytics.reports.context import ReportContext
from usage_analytics.request_turns import ContextItem, ItemOrigin, Session
from usage_analytics.text_report import section, table

# Only request pairs that added a meaningful amount of mostly one kind of content are used.
MIN_ADDED_CHARS = 4000
DOMINANT_SHARE = 0.9
# The second request must read the first one back from cache, which shows nothing was dropped.
CACHE_HIT_SHARE = 0.98
MIN_PAIRS_SHOWN = 8
MIXED = "mixed content"


@dataclass
class Ratio:
    pairs: int = 0
    chars: int = 0
    tokens: int = 0

    @property
    def chars_per_token(self) -> float:
        return self.chars / self.tokens if self.tokens else 0.0


def _label(item: ContextItem) -> str:
    if item.origin == ItemOrigin.TOOL_RESULT:
        return f"tool result: {item.tool.name if item.tool else 'unknown'}"
    if item.origin == ItemOrigin.ATTACHMENT:
        return f"attachment: {item.attachment.kind}"
    return item.origin.value


def calibration(sessions: Sequence[Session]) -> Dict[Tuple[str, str], Ratio]:
    """Characters per token keyed by (model family, kind of content added)."""
    ratios: Dict[Tuple[str, str], Ratio] = defaultdict(Ratio)
    for session in sessions:
        for previous, turn in zip(session.turns, session.turns[1:]):
            # `previous` may lie outside the range: it is only the baseline for what `turn` added.
            if not turn.counted or previous.model != turn.model:
                continue
            if not is_gateway_model(turn.model) and turn.usage.cache_read < CACHE_HIT_SHARE * previous.usage.context:
                continue
            by_label: Counter = Counter()
            for item in turn.added:
                by_label[_label(item)] += item.chars
            chars = sum(by_label.values())
            # The previous response, thinking included, is sent back as input.
            added_tokens = turn.usage.context - previous.usage.context - previous.usage.output
            if chars < MIN_ADDED_CHARS or not 0 < added_tokens < chars:
                continue
            label, largest = by_label.most_common(1)[0]
            for key in (label if largest >= DOMINANT_SHARE * chars else MIXED, "all content"):
                ratio = ratios[(model_family(turn.model), key)]
                ratio.pairs += 1
                ratio.chars += chars
                ratio.tokens += added_tokens
    return dict(ratios)


def render(context: ReportContext) -> str:
    rows = [
        [family, label, ratio.pairs, f"{ratio.chars_per_token:.2f}"]
        for (family, label), ratio in sorted(calibration(context.sessions).items())
        if ratio.pairs >= MIN_PAIRS_SHOWN
    ]
    return section(
        "Calibration",
        "Compare the 'all content' rows with the constants in token_rates.py.\n",
        table(["model family", "content added", "request pairs", "characters per token"], rows),
    )
