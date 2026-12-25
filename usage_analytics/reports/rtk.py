"""RTK report: what RTK's own log claims it saved, what could really have reached context, and bypasses."""
from __future__ import annotations

import re
import sqlite3
import urllib.parse
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Sequence

from usage_analytics.date_buckets import NO_DATE, utc_day
from usage_analytics.reports.context import ReportContext
from usage_analytics.request_turns import Session
from usage_analytics.text_report import percent, section, table, tokens
from usage_analytics.transcript_records import ToolCall, ToolName

# Claude Code truncates Bash output past this many characters, so raw output beyond it could
# never have reached the model. RTK estimates tokens as characters / 4.
HARNESS_BASH_CAP_CHARS = 30_000
RTK_CHARS_PER_TOKEN = 4
CAP_TOKENS = HARNESS_BASH_CAP_CHARS // RTK_CHARS_PER_TOKEN

CATEGORY_CHECKS = "tests, lint, type-check, build"
CATEGORY_GIT = "git and diffs"
CATEGORY_FILES = "file viewing and search"
CATEGORY_OTHER = "everything else"
_CATEGORY_VERBS = {
    CATEGORY_CHECKS: {"vitest", "tsc", "lint", "eslint", "npm", "npx", "pnpm", "prettier", "pytest", "cargo",
                      "jest", "playwright", "next", "ruff", "mypy", "go", "test"},
    CATEGORY_GIT: {"git", "gh", "diff"},
    CATEGORY_FILES: {"read", "grep", "ls", "find", "wc", "tree", "json", "log"},
}
LARGEST_COMMANDS_SHOWN = 6
BYPASS_VERBS_SHOWN = 10
# How far back to look for the filtered run that an `rtk proxy` call repeats.
RERUN_LOOKBACK = 6
_PROXY_CALL = re.compile(r"\brtk proxy\s+(\S+)")


@dataclass
class RtkCommand:
    timestamp: str
    original: str
    rewritten: str
    raw_tokens: int
    filtered_tokens: int
    saved_tokens: int


@dataclass
class CategoryTotal:
    commands: int = 0
    unchanged: int = 0  # commands where the filter saved nothing
    claimed: int = 0
    capped: int = 0


@dataclass
class BypassStats:
    bash_calls: int = 0
    rewritten: int = 0
    proxy_calls: int = 0
    proxy_first: int = 0  # Bash calls that begin with `rtk proxy`
    reruns: int = 0  # of those, how many repeat a command run through the filter just before
    verbs: Counter = field(default_factory=Counter)


def read_history(db_path: str) -> List[RtkCommand]:
    uri = "file:" + urllib.parse.quote(db_path) + "?mode=ro"
    connection = sqlite3.connect(uri, uri=True)
    try:
        rows = connection.execute(
            "select timestamp, original_cmd, rtk_cmd, input_tokens, output_tokens, saved_tokens from commands"
        ).fetchall()
    finally:
        connection.close()
    return [RtkCommand(*row) for row in rows]


def capped_saving(command: RtkCommand) -> int:
    """Saving if raw and filtered output are both limited to what the harness would pass on."""
    return min(command.raw_tokens, CAP_TOKENS) - min(command.filtered_tokens, CAP_TOKENS)


def command_category(command: RtkCommand) -> str:
    words = command.rewritten.split()
    verb = words[1] if len(words) > 1 and words[0] == "rtk" else ""
    for category, verbs in _CATEGORY_VERBS.items():
        if verb in verbs:
            return category
    return CATEGORY_OTHER


def category_totals(commands: Sequence[RtkCommand]) -> Dict[str, CategoryTotal]:
    totals: Dict[str, CategoryTotal] = defaultdict(CategoryTotal)
    for command in commands:
        total = totals[command_category(command)]
        total.commands += 1
        total.unchanged += command.saved_tokens <= 0
        total.claimed += command.saved_tokens
        total.capped += capped_saving(command)
    return dict(totals)


def _first_words(command: str) -> str:
    return " ".join(re.sub(r"^rtk (proxy\s+)?", "", command.strip()).split()[:2])


def _filtered_words(tool: ToolCall, rewritten: bool) -> Optional[str]:
    """The first words of a command whose output went through RTK's filter, else None."""
    command = tool.command.lstrip()
    if command.startswith("rtk proxy") or not (rewritten or command.startswith("rtk ")):
        return None
    return _first_words(command)


def _add_bash_call(
    stats: BypassStats, tool: ToolCall, rewritten: bool, history: Sequence[Optional[str]]
) -> None:
    """`history` holds `_filtered_words` of each earlier Bash call in the session."""
    stats.bash_calls += 1
    stats.rewritten += rewritten
    verbs = _PROXY_CALL.findall(tool.command)
    stats.proxy_calls += bool(verbs)
    stats.verbs.update(verb.rsplit("/", 1)[-1] for verb in verbs)
    if tool.command.lstrip().startswith("rtk proxy"):
        stats.proxy_first += 1
        stats.reruns += _first_words(tool.command) in history[-RERUN_LOOKBACK:]


def bypass_stats(sessions: Sequence[Session]) -> BypassStats:
    stats = BypassStats()
    rewritten_ids = {
        item.tool.tool_use_id
        for session in sessions
        for turn in session.turns
        for item in turn.added
        if item.rtk_rewritten and item.tool
    }
    for session in sessions:
        # Uncounted calls are history too: a counted call can repeat one of them.
        history: List[Optional[str]] = []
        for turn in session.turns:
            for tool in turn.tools:
                if tool.name != ToolName.BASH:
                    continue
                rewritten = tool.tool_use_id in rewritten_ids
                if turn.counted:
                    _add_bash_call(stats, tool, rewritten, history)
                history.append(_filtered_words(tool, rewritten))
    return stats


def _history_text(commands: Sequence[RtkCommand]) -> List[str]:
    claimed = sum(command.saved_tokens for command in commands)
    raw = sum(command.raw_tokens for command in commands)
    over_cap = [command for command in commands if command.raw_tokens > CAP_TOKENS]
    unchanged = sum(1 for command in commands if command.saved_tokens <= 0)
    days = sorted(utc_day(command.timestamp) or NO_DATE for command in commands)
    return [
        f"RTK log: {len(commands)} commands, {days[0]} to {days[-1]}",
        f"Claimed saving: {tokens(claimed)} of {tokens(raw)} raw ({percent(claimed, raw)})",
        f"Saving with output capped at {HARNESS_BASH_CAP_CHARS} characters per command: "
        f"{tokens(sum(capped_saving(command) for command in commands))}",
        f"Commands with raw output over the cap: {len(over_cap)}, claiming "
        f"{tokens(sum(command.saved_tokens for command in over_cap))}",
        f"Commands the filter left unchanged: {unchanged} ({percent(unchanged, len(commands))})",
    ]


def _categories_table(commands: Sequence[RtkCommand]) -> str:
    rows = [
        [category, total.commands, percent(total.unchanged, total.commands), tokens(total.claimed),
         tokens(total.capped)]
        for category, total in sorted(category_totals(commands).items(), key=lambda entry: -entry[1].capped)
    ]
    return table(["category", "commands", "unchanged", "claimed saving", "capped saving"], rows)


def _largest_table(commands: Sequence[RtkCommand]) -> str:
    largest = sorted(commands, key=lambda command: -command.saved_tokens)[:LARGEST_COMMANDS_SHOWN]
    rows = [
        [command.original[:70], utc_day(command.timestamp) or NO_DATE, tokens(command.saved_tokens), tokens(capped_saving(command))]
        for command in largest
    ]
    return table(["largest claimed savings", "date", "claimed", "capped"], rows)


def _bypass_text(stats: BypassStats) -> List[str]:
    bypassed = sum(stats.verbs.values())
    verbs = ", ".join(
        f"{verb} {count} ({percent(count, bypassed)})" for verb, count in stats.verbs.most_common(BYPASS_VERBS_SHOWN)
    )
    return [
        f"Bash calls in transcripts: {stats.bash_calls}, rewritten by the RTK hook: {stats.rewritten}",
        f"Calls using `rtk proxy` to skip the filter: {stats.proxy_calls} "
        f"({percent(stats.proxy_calls, stats.bash_calls)})",
        f"Calls starting with `rtk proxy`: {stats.proxy_first}, of which {stats.reruns} repeat a command "
        f"run through the filter in the previous {RERUN_LOOKBACK} Bash calls",
        f"Commands run through `rtk proxy`: {bypassed}. Most bypassed: {verbs}",
    ]


def render(context: ReportContext) -> str:
    commands = [
        command for command in read_history(context.rtk_history_db) if context.window.contains(command.timestamp)
    ]
    if not commands:
        return section("RTK", "No RTK commands logged in this date range.")
    return section(
        "RTK",
        *_history_text(commands),
        "",
        _categories_table(commands),
        "",
        _largest_table(commands),
        "",
        *_bypass_text(bypass_stats(context.sessions)),
    )
