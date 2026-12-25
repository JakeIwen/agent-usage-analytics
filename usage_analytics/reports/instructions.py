"""Instruction files report: how big CLAUDE.md and AGENTS.md files are and how often one is loaded twice."""
from __future__ import annotations

import glob
import os
import re
from collections import Counter
from dataclasses import dataclass, field, replace
from typing import Dict, List, Sequence, Tuple

from usage_analytics.context_sources import Source, instruction_source
from usage_analytics.data_paths import HOME, INSTRUCTION_FILENAMES
from usage_analytics.reports.context import ReportContext
from usage_analytics.request_turns import ContextItem, ItemOrigin, Session, latest_working_session
from usage_analytics.text_report import percent, section, table, tokens
from usage_analytics.token_rates import CLAUDE_5_CHARS_PER_TOKEN
from usage_analytics.transcript_records import AttachmentKind, ToolName

CHANNEL_START = "loaded at session start"
CHANNEL_INJECTED = "injected when a tool touched the directory"
CHANNEL_READ = "read with the Read tool"
CHANNEL_SHELL = "read in the shell"

PREAMBLE = "(before the first heading)"
_INSTRUCTION_FILE = r"\S*(?:AGENTS|CLAUDE)\.md"
_SHELL_READ = re.compile(r"\b(?:cat|sed|head|tail|nl|less|bat)\b[^|;&]*?(" + _INSTRUCTION_FILE + ")")
_INJECTED_PATH = re.compile(r"Contents of (" + _INSTRUCTION_FILE + "):")
# Agent worktrees hold a copy of the repo's file at a different path.
_WORKTREE_SEGMENT = re.compile(r"/\.claude/worktrees/[^/]+")


@dataclass
class InstructionLoad:
    channel: str
    path: str
    chars: int
    counted: bool = True  # whether the request it was first sent with is


@dataclass
class RepeatedLoads:
    """Counted loads. Whether one is a repeat depends on every earlier load in its transcript."""

    transcripts: int = 0  # transcripts that loaded a project instruction file
    repeated: int = 0  # of those, how many loaded a file they already had
    most_copies: int = 0  # of a file loaded, including copies from before the date range
    repeat_chars: int = 0  # characters in second and later copies
    by_channel: Counter = field(default_factory=Counter)


def claude_md_sections(path: str) -> List[Tuple[str, int]]:
    """(heading, characters) for each `## ` section of a markdown file."""
    with open(path, errors="replace") as handle:
        text = handle.read()
    sections: List[Tuple[str, int]] = []
    for part in re.split(r"\n(?=## )", text):
        if part.strip():
            heading = part.splitlines()[0] if part.startswith("## ") else PREAMBLE
            sections.append((heading.lstrip("# ").strip(), len(part)))
    return sections


def project_instruction_files(repos_root: str) -> List[Tuple[str, int]]:
    """(path, characters) of each repo's top-level instruction files, largest first."""
    files = []
    for name in INSTRUCTION_FILENAMES:
        for path in glob.glob(os.path.join(repos_root, "*", name)):
            with open(path, errors="replace") as handle:
                files.append((path.replace(HOME, "~"), len(handle.read())))
    return sorted(files, key=lambda entry: -entry[1])


def latest_start_files(sessions: Sequence[Session]) -> List[Tuple[str, int]]:
    """Instruction files loaded at the start of the most recent working main session."""
    session = latest_working_session(sessions)
    if session is None:
        return []
    # Later instruction attachments in a session only carry files that changed.
    for item in session.turns[0].added:
        if item.attachment and item.attachment.kind == AttachmentKind.INSTRUCTIONS:
            return [(path.replace(HOME, "~"), chars) for path, chars in item.attachment.instruction_files]
    return []


def _loads(item: ContextItem) -> List[InstructionLoad]:
    """Project instruction files this context item brought in."""
    if item.origin == ItemOrigin.TOOL_RESULT and item.tool:
        if item.tool.name == ToolName.READ and os.path.basename(item.tool.file_path) in INSTRUCTION_FILENAMES:
            return [InstructionLoad(CHANNEL_READ, item.tool.file_path, item.chars)]
        match = _SHELL_READ.search(item.tool.command) if item.tool.name == ToolName.BASH else None
        return [InstructionLoad(CHANNEL_SHELL, match.group(1), item.chars)] if match else []
    attachment = item.attachment
    if attachment is None:
        return []
    if attachment.kind == AttachmentKind.INSTRUCTIONS:
        return [
            InstructionLoad(CHANNEL_START, path, chars)
            for path, chars in attachment.instruction_files
            if instruction_source(path) == Source.PROJECT_INSTRUCTIONS
        ]
    match = _INJECTED_PATH.search(attachment.content_head) if attachment.kind == AttachmentKind.HOOK_CONTEXT else None
    return [InstructionLoad(CHANNEL_INJECTED, match.group(1), item.chars)] if match else []


def _copies_by_file(loads: Sequence[InstructionLoad]) -> List[List[InstructionLoad]]:
    """Group loads of the same file.

    A relative shell path is assumed to be the file loaded most often so far or, before any, the next
    one loaded. Only earlier loads decide, so a load means the same file whatever the date range.
    """
    groups: Dict[str, List[InstructionLoad]] = {}
    times_loaded: Counter = Counter()
    unresolved: List[InstructionLoad] = []
    for load in loads:
        if os.path.isabs(load.path):
            path = _WORKTREE_SEGMENT.sub("", load.path)
            if not groups:
                groups[path] = unresolved
            groups.setdefault(path, []).append(load)
            times_loaded[path] += 1
        elif groups:
            groups[max(times_loaded, key=lambda path: times_loaded[path])].append(load)
        else:
            unresolved.append(load)
    return list(groups.values()) or [unresolved]


def _loads_up_to_last_counted(session: Session) -> List[InstructionLoad]:
    """In order. Later loads happened after the date range, so they cannot make one in it a repeat."""
    loads = [
        replace(load, counted=turn.counted)
        for turn in session.turns for item in turn.added for load in _loads(item)
    ]
    while loads and not loads[-1].counted:
        loads.pop()
    return loads


def repeated_loads(sessions: Sequence[Session]) -> RepeatedLoads:
    result = RepeatedLoads()
    for session in sessions:
        loads = _loads_up_to_last_counted(session)
        if not loads:
            continue
        result.transcripts += 1
        result.by_channel.update(load.channel for load in loads if load.counted)
        loaded_again = False
        for copies in _copies_by_file(loads):
            if not any(load.counted for load in copies):
                continue
            result.most_copies = max(result.most_copies, len(copies))
            largest = copies[0].chars
            for load in copies[1:]:
                if load.counted:
                    loaded_again = True
                    # One full copy is needed, so a repeat costs the smaller of itself and the
                    # largest so far. Summed, that is every character outside the largest copy.
                    result.repeat_chars += min(load.chars, largest)
                largest = max(largest, load.chars)
        result.repeated += loaded_again
    return result


def _sized_table(label: str, entries: Sequence[Tuple[str, int]], with_share: bool = False) -> str:
    total = sum(chars for _, chars in entries)
    rows = []
    for name, chars in entries:
        row = [name, chars, tokens(chars / CLAUDE_5_CHARS_PER_TOKEN)]
        rows.append(row + [percent(chars, total)] if with_share else row)
    headers = [label, "characters", "tokens per request"] + (["share"] if with_share else [])
    return table(headers, rows)


def _repeats_text(loads: RepeatedLoads) -> str:
    lines = [
        f"Transcripts that loaded a project instruction file: {loads.transcripts}",
        f"Loaded the same file more than once: {loads.repeated} (most copies in one transcript: {loads.most_copies})",
        f"Characters in second and later copies: {loads.repeat_chars}",
    ]
    lines += [f"  {channel}: {count}" for channel, count in loads.by_channel.most_common()]
    return "\n".join(lines)


def render(context: ReportContext) -> str:
    sessions = context.sessions
    return section(
        "Instruction files",
        "Token figures use the Opus/Fable rate; every request in a session re-reads these files.\n",
        _sized_table("loaded at the start of the latest main session", latest_start_files(sessions)),
        "",
        _sized_table("global CLAUDE.md section", claude_md_sections(context.global_claude_md), with_share=True),
        "",
        _sized_table("project instruction file on disk", project_instruction_files(context.repos_root)),
        "",
        _repeats_text(repeated_loads(sessions)),
    )
