"""Handoff notes report: how often agents read and write .agent/handoffs notes and what that costs."""
from __future__ import annotations

import glob
import os
from collections import defaultdict
from dataclasses import dataclass
from typing import Dict, List, Sequence, Tuple

from usage_analytics.context_carry import CarryIndex
from usage_analytics.data_paths import HANDOFF_DIR, HOME
from usage_analytics.reports.context import ReportContext
from usage_analytics.request_turns import ItemOrigin, Session
from usage_analytics.text_report import section, table, tokens
from usage_analytics.transcript_records import ToolName
from usage_analytics.usage_groups import UsageGroup, usage_group

LARGEST_NOTES_SHOWN = 8


@dataclass
class HandoffActivity:
    reads: int = 0
    read_chars: int = 0
    shell_commands: int = 0
    shell_chars: int = 0
    writes: int = 0
    written_chars: int = 0
    reread_tokens: float = 0.0  # read and shell output summed over every request that carried it


def handoff_activity(sessions: Sequence[Session]) -> Dict[UsageGroup, HandoffActivity]:
    """Activity of counted requests, plus what earlier reads still cost them as re-read input."""
    activity: Dict[UsageGroup, HandoffActivity] = defaultdict(HandoffActivity)
    for session in sessions:
        carry = CarryIndex(session)
        for index, turn in enumerate(session.turns):
            entry = activity[usage_group(session.is_subagent, turn.model)]
            for item in turn.added:
                tool = item.tool if item.origin == ItemOrigin.TOOL_RESULT else None
                if tool is None:
                    continue
                is_read = tool.name == ToolName.READ and HANDOFF_DIR in tool.file_path
                is_shell = tool.name == ToolName.BASH and HANDOFF_DIR in tool.command
                if not is_read and not is_shell:
                    continue
                entry.reread_tokens += carry.item_tokens(index, item.chars)
                if turn.counted and is_read:
                    entry.reads += 1
                    entry.read_chars += item.chars
                elif turn.counted:
                    entry.shell_commands += 1
                    entry.shell_chars += item.chars
            for tool in turn.tools if turn.counted else []:
                if tool.name in (ToolName.WRITE, ToolName.EDIT) and HANDOFF_DIR in tool.file_path:
                    entry.writes += 1
                    entry.written_chars += tool.payload_chars
    return dict(activity)


def notes_on_disk(repos_root: str) -> List[Tuple[str, int]]:
    """(path, bytes) of every handoff note under the repos root, largest first."""
    paths = glob.glob(os.path.join(repos_root, "*", HANDOFF_DIR, "*.md"))
    return sorted(((path.replace(HOME, "~"), os.path.getsize(path)) for path in paths), key=lambda entry: -entry[1])


def _activity_table(activity: Dict[UsageGroup, HandoffActivity]) -> str:
    rows = [
        [group.value, entry.reads, entry.read_chars, entry.shell_commands, entry.shell_chars,
         tokens(entry.reread_tokens), entry.writes, entry.written_chars]
        for group, entry in activity.items()
        if entry.reads or entry.shell_commands or entry.writes or entry.reread_tokens
    ]
    headers = ["group", "reads", "read chars", "shell commands", "shell chars", "input tokens",
               "writes and edits", "written chars"]
    return table(headers, rows)


def render(context: ReportContext) -> str:
    notes = notes_on_disk(context.repos_root)
    return section(
        "Handoff notes",
        _activity_table(handoff_activity(context.sessions)),
        "",
        f"Notes on disk: {len(notes)} files, {sum(size for _, size in notes)} bytes",
        table(["largest notes", "bytes"], notes[:LARGEST_NOTES_SHOWN]),
    )
