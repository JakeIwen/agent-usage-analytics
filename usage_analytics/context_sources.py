"""Names what each piece of context is: a config file, a skill, tool output, and so on."""
from __future__ import annotations

import os
from enum import Enum
from typing import List, Tuple

from usage_analytics.data_paths import CLAUDE_HOME, HANDOFF_DIR, HOME, INSTRUCTION_FILENAMES
from usage_analytics.request_turns import ContextItem, ItemOrigin
from usage_analytics.transcript_records import AttachmentKind, AttachmentRecord, ToolName

# How a skill body announces itself when the harness injects it.
SKILL_BODY_MARKER = "Base directory for this skill"


class Source(str, Enum):
    ASSISTANT_OUTPUT = "assistant output (text, thinking, tool calls)"
    SHELL_RTK = "shell output, RTK-rewritten"
    SHELL_PLAIN = "shell output, not rewritten"
    FILE_READS = "file reads"
    HANDOFF_READS = "handoff notes read"
    INSTRUCTION_READS = "AGENTS.md/CLAUDE.md read by the agent"
    SKILL_FILE_READS = "skill and plugin files read"
    SUBAGENT_REPORTS = "subagent reports"
    EDIT_CONFIRMATIONS = "edit and write confirmations"
    OTHER_TOOL_RESULTS = "other tool results"
    SKILL_BODIES = "skill bodies loaded on use"
    INJECTED_TEXT = "other injected user-role text"
    PROMPTS = "user prompts and subagent briefs"
    SYSTEM_PROMPT = "system prompt"
    GLOBAL_CLAUDE_MD = "global CLAUDE.md"
    GLOBAL_RTK_MD = "global RTK.md"
    GLOBAL_ABOUT_ME = "global ABOUT-ME.md"
    GLOBAL_OTHER = "other global instruction files"
    AUTO_MEMORY = "auto-memory index"
    HOME_AGENTS_MD = "~/AGENTS.md"
    PROJECT_INSTRUCTIONS = "project AGENTS.md/CLAUDE.md at start"
    INSTRUCTIONS_WRAPPER = "instructions wrapper text"
    SKILL_LISTING = "skill listing"
    INJECTED_INSTRUCTIONS = "AGENTS.md injected on tool call"
    HOOK_CONTEXT = "other hook context"
    STOP_HOOK_FEEDBACK = "stop-hook feedback"
    NESTED_MEMORY = "nested memory files"
    QUEUED_MESSAGES = "queued messages and task notifications"
    FILE_CHANGE_NOTICES = "file-changed notices"
    TOOL_LISTINGS = "deferred-tool, agent and MCP listings"
    HARNESS_REMINDERS = "other harness reminders"


_GLOBAL_FILES = {"CLAUDE.md": Source.GLOBAL_CLAUDE_MD, "RTK.md": Source.GLOBAL_RTK_MD,
                 "ABOUT-ME.md": Source.GLOBAL_ABOUT_ME}

_ATTACHMENT_SOURCES = {
    AttachmentKind.SKILL_LISTING: Source.SKILL_LISTING,
    AttachmentKind.INVOKED_SKILLS: Source.SKILL_BODIES,
    AttachmentKind.HOOK_BLOCKING_ERROR: Source.STOP_HOOK_FEEDBACK,
    AttachmentKind.NESTED_MEMORY: Source.NESTED_MEMORY,
    AttachmentKind.QUEUED_COMMAND: Source.QUEUED_MESSAGES,
    AttachmentKind.EDITED_TEXT_FILE: Source.FILE_CHANGE_NOTICES,
    AttachmentKind.DEFERRED_TOOLS: Source.TOOL_LISTINGS,
    AttachmentKind.AGENT_LISTING: Source.TOOL_LISTINGS,
    AttachmentKind.MCP_INSTRUCTIONS: Source.TOOL_LISTINGS,
}

_TOOL_SOURCES = {
    ToolName.AGENT: Source.SUBAGENT_REPORTS,
    ToolName.TASK: Source.SUBAGENT_REPORTS,
    ToolName.SKILL: Source.SKILL_BODIES,
    ToolName.EDIT: Source.EDIT_CONFIRMATIONS,
    ToolName.WRITE: Source.EDIT_CONFIRMATIONS,
    ToolName.NOTEBOOK_EDIT: Source.EDIT_CONFIRMATIONS,
}


def instruction_source(path: str) -> Source:
    """Which instruction file a path loaded at session start is."""
    directory, name = os.path.split(path)
    if directory == CLAUDE_HOME:
        return _GLOBAL_FILES.get(name, Source.GLOBAL_OTHER)
    if f"{os.sep}memory{os.sep}" in path and path.startswith(CLAUDE_HOME):
        return Source.AUTO_MEMORY
    if directory == HOME:
        return Source.HOME_AGENTS_MD
    return Source.PROJECT_INSTRUCTIONS


def read_source(path: str) -> Source:
    if HANDOFF_DIR in path:
        return Source.HANDOFF_READS
    if os.path.basename(path) in INSTRUCTION_FILENAMES:
        return Source.INSTRUCTION_READS
    if "/skills/" in path or "/plugins/" in path:
        return Source.SKILL_FILE_READS
    return Source.FILE_READS


def _classify_tool_result(item: ContextItem) -> Source:
    name = item.tool.name if item.tool else ""
    if name == ToolName.READ:
        return read_source(item.tool.file_path)
    if name == ToolName.BASH:
        return Source.SHELL_RTK if item.rtk_rewritten else Source.SHELL_PLAIN
    return _TOOL_SOURCES.get(name, Source.OTHER_TOOL_RESULTS)


def _classify_instructions(attachment: AttachmentRecord, rendered_chars: int) -> List[Tuple[Source, int]]:
    parts = [(instruction_source(path), chars) for path, chars in attachment.instruction_files]
    wrapper = rendered_chars - sum(chars for _, chars in parts)
    return parts + ([(Source.INSTRUCTIONS_WRAPPER, wrapper)] if wrapper > 0 else [])


def _is_injected_instruction_file(attachment: AttachmentRecord) -> bool:
    head = attachment.content_head
    return "Contents of" in head and any(name in head for name in INSTRUCTION_FILENAMES)


def _classify_attachment(item: ContextItem) -> List[Tuple[Source, int]]:
    attachment = item.attachment
    if attachment.kind == AttachmentKind.PROMPT_SNAPSHOT:
        return [(Source.SYSTEM_PROMPT, attachment.system_prompt_chars)]
    if attachment.kind == AttachmentKind.INSTRUCTIONS:
        return _classify_instructions(attachment, item.chars)
    if attachment.kind == AttachmentKind.HOOK_CONTEXT:
        injected = _is_injected_instruction_file(attachment)
        return [(Source.INJECTED_INSTRUCTIONS if injected else Source.HOOK_CONTEXT, item.chars)]
    return [(_ATTACHMENT_SOURCES.get(attachment.kind, Source.HARNESS_REMINDERS), item.chars)]


def classify(item: ContextItem) -> List[Tuple[Source, int]]:
    """Split one context item into (source, characters) parts."""
    if item.origin == ItemOrigin.TOOL_RESULT:
        return [(_classify_tool_result(item), item.chars)]
    if item.origin == ItemOrigin.USER_TEXT:
        return [(Source.PROMPTS, item.chars)]
    if item.origin == ItemOrigin.INJECTED_TEXT:
        is_skill = SKILL_BODY_MARKER in item.head or "<command-name>" in item.head
        return [(Source.SKILL_BODIES if is_skill else Source.INJECTED_TEXT, item.chars)]
    return _classify_attachment(item)
