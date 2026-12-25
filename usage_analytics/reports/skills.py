"""Skills report: the size of the skill listing, which skills get called, and how big their bodies are."""
from __future__ import annotations

import os
import re
from collections import Counter, defaultdict
from dataclasses import dataclass
from typing import Dict, List, Sequence, Tuple

from usage_analytics.context_carry import CarryIndex
from usage_analytics.context_sources import SKILL_BODY_MARKER
from usage_analytics.reports.context import ReportContext
from usage_analytics.request_turns import ItemOrigin, Session, counted_turns, latest_working_session
from usage_analytics.text_report import percent, section, table, tokens
from usage_analytics.token_rates import CLAUDE_5_CHARS_PER_TOKEN
from usage_analytics.transcript_records import AttachmentKind, ToolName
from usage_analytics.usage_groups import UsageGroup, usage_group

NO_PLUGIN = "(built-in or user skill)"
LARGEST_ENTRIES_SHOWN = 8
_ENTRY_START = re.compile(r"\n(?=- [\w:.-]+: )")
_ENTRY_NAME = re.compile(r"- ([\w:.-]+): ")
_BODY_DIRECTORY = re.compile(re.escape(SKILL_BODY_MARKER) + r": (\S+)")


@dataclass
class BodyStat:
    loads: int = 0  # 0 for a body loaded before the date range that later requests still carry
    largest_chars: int = 0
    reread_tokens: float = 0.0  # body tokens summed over every request that carried them


def listing_entries(listing_text: str) -> List[Tuple[str, int]]:
    """(skill name, characters) for each entry of a skill listing."""
    entries = []
    for part in _ENTRY_START.split(listing_text):
        match = _ENTRY_NAME.match(part)
        if match:
            entries.append((match.group(1), len(part)))
    return entries


def plugin_of(skill_name: str) -> str:
    return skill_name.split(":")[0] if ":" in skill_name else NO_PLUGIN


def latest_listing(sessions: Sequence[Session]) -> str:
    """Full skill listing sent at the start of the most recent working main session."""
    session = latest_working_session(sessions)
    for turn in session.turns if session else []:
        for item in turn.added:
            if item.attachment and item.attachment.kind == AttachmentKind.SKILL_LISTING:
                if item.attachment.listing_text:
                    return item.attachment.listing_text
    return ""


def skill_calls(sessions: Sequence[Session]) -> Dict[UsageGroup, Counter]:
    calls: Dict[UsageGroup, Counter] = defaultdict(Counter)
    for session, turn in counted_turns(sessions):
        for tool in turn.tools:
            if tool.name == ToolName.SKILL:
                calls[usage_group(session.is_subagent, turn.model)][tool.skill] += 1
    return dict(calls)


def skill_bodies(sessions: Sequence[Session]) -> Dict[str, BodyStat]:
    """Skill bodies injected into context, keyed by the skill's directory name."""
    bodies: Dict[str, BodyStat] = defaultdict(BodyStat)
    for session in sessions:
        carry = CarryIndex(session)
        for index, turn in enumerate(session.turns):
            if not carry.item_requests(index):
                continue
            for item in turn.added:
                match = _BODY_DIRECTORY.search(item.head) if item.origin == ItemOrigin.INJECTED_TEXT else None
                if match:
                    stat = bodies[os.path.basename(match.group(1).rstrip("/"))]
                    stat.loads += turn.counted
                    stat.largest_chars = max(stat.largest_chars, item.chars)
                    stat.reread_tokens += carry.item_tokens(index, item.chars)
    return dict(bodies)


def _listing_tables(listing_text: str) -> List[str]:
    entries = listing_entries(listing_text)
    total = len(listing_text)
    by_plugin: Counter = Counter()
    for name, chars in entries:
        by_plugin[plugin_of(name)] += chars
    summary = (
        f"Latest listing: {len(entries)} skills, {total} characters, "
        f"about {tokens(total / CLAUDE_5_CHARS_PER_TOKEN)} tokens on every request."
    )
    plugins = table(["plugin", "characters", "share"],
                    [[name, chars, percent(chars, total)] for name, chars in by_plugin.most_common()])
    largest = sorted(entries, key=lambda entry: -entry[1])[:LARGEST_ENTRIES_SHOWN]
    return [summary, "", plugins, "", table(["largest listing entries", "characters"], largest)]


def _calls_table(calls: Dict[UsageGroup, Counter], listed: Sequence[str]) -> List[str]:
    rows = [
        [skill, group.value, count]
        for group, by_skill in calls.items()
        for skill, count in by_skill.most_common()
    ]
    called = {skill for by_skill in calls.values() for skill in by_skill}
    unused = len([name for name in listed if name not in called])
    return [
        table(["skill called", "caller", "calls"], sorted(rows, key=lambda row: -row[2])),
        f"\nListed skills never called with the Skill tool: {unused} of {len(listed)}",
    ]


def _bodies_table(bodies: Dict[str, BodyStat]) -> str:
    rows = [
        [name, stat.loads, stat.largest_chars, tokens(stat.reread_tokens)]
        for name, stat in sorted(bodies.items(), key=lambda entry: -entry[1].reread_tokens)
    ]
    return table(["skill body", "loads", "largest (characters)", "input tokens"], rows)


def render(context: ReportContext) -> str:
    sessions = context.sessions
    listing = latest_listing(sessions)
    listed = [name for name, _ in listing_entries(listing)]
    return section(
        "Skills",
        *_listing_tables(listing),
        "",
        *_calls_table(skill_calls(sessions), listed),
        "",
        _bodies_table(skill_bodies(sessions)),
    )
