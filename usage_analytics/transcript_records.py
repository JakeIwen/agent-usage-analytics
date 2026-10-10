"""Reads Claude Code transcript files (~/.claude/projects/**/*.jsonl) into typed records."""
from __future__ import annotations

import glob
import json
import os
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Optional, Tuple, Union

# Text the RTK PreToolUse hook prints when it rewrites a Bash command.
RTK_REWRITE_MARKER = "RTK auto-rewrite"
# Enough of a message to recognise what it is (a skill body names its directory up front).
HEAD_CHARS = 300


class ToolName:
    BASH = "Bash"
    READ = "Read"
    SKILL = "Skill"
    EDIT = "Edit"
    WRITE = "Write"
    NOTEBOOK_EDIT = "NotebookEdit"
    AGENT = "Agent"
    TASK = "Task"


class AttachmentKind:
    INSTRUCTIONS = "instructions"
    SKILL_LISTING = "skill_listing"
    INVOKED_SKILLS = "invoked_skills"
    PROMPT_SNAPSHOT = "prompt_snapshot"
    HOOK_CONTEXT = "hook_additional_context"
    HOOK_BLOCKING_ERROR = "hook_blocking_error"
    NESTED_MEMORY = "nested_memory"
    QUEUED_COMMAND = "queued_command"
    EDITED_TEXT_FILE = "edited_text_file"
    DEFERRED_TOOLS = "deferred_tools_delta"
    AGENT_LISTING = "agent_listing_delta"
    MCP_INSTRUCTIONS = "mcp_instructions_delta"


class SystemSubtype:
    COMPACT_BOUNDARY = "compact_boundary"
    STOP_HOOK_SUMMARY = "stop_hook_summary"


@dataclass
class TokenUsage:
    input: int = 0  # uncached input
    cache_write: int = 0
    cache_read: int = 0
    output: int = 0  # includes thinking
    thinking: int = 0

    @property
    def context(self) -> int:
        """Everything sent to the model for this request."""
        return self.input + self.cache_write + self.cache_read


@dataclass
class ToolCall:
    tool_use_id: str
    name: str
    command: str = ""
    file_path: str = ""
    skill: str = ""
    payload_chars: int = 0  # text the model wrote into the call (file content, briefs)
    input_chars: int = 0


@dataclass
class AssistantRecord:
    timestamp: str
    request_id: str
    model: str
    usage: TokenUsage
    tools: List[ToolCall]
    text_chars: int
    skill: str
    effort: str


@dataclass
class UserRecord:
    timestamp: str
    tool_results: List[Tuple[str, int]]  # (tool_use_id, characters)
    text_chars: int
    is_meta: bool
    head: str


@dataclass
class AttachmentRecord:
    timestamp: str
    kind: str
    rendered_chars: int  # what the harness actually put in front of the model
    hook_event: str = ""
    tool_use_id: str = ""
    content_head: str = ""
    rtk_rewrite: bool = False
    instruction_files: List[Tuple[str, int]] = field(default_factory=list)  # (path, characters)
    listing_text: str = ""  # set only for a full skill listing
    system_prompt_chars: int = 0


@dataclass
class SystemRecord:
    timestamp: str
    subtype: str
    hook_commands: List[str] = field(default_factory=list)


Record = Union[AssistantRecord, UserRecord, AttachmentRecord, SystemRecord]


@dataclass
class Transcript:
    path: str  # relative to the projects root
    project: str
    session: str
    is_subagent: bool
    is_workflow: bool
    records: List[Record]


def text_chars(value: Any) -> int:
    """Characters of model-visible text in a message content value; images count as zero."""
    if value is None:
        return 0
    if isinstance(value, str):
        return len(value)
    if isinstance(value, list):
        return sum(text_chars(part) for part in value)
    if isinstance(value, dict):
        if value.get("type") == "image":
            return 0
        if isinstance(value.get("text"), str):
            return len(value["text"])
        if "content" in value:
            return text_chars(value["content"])
        return len(json.dumps(value))
    return len(str(value))


_PAYLOAD_KEYS = ("content", "new_string", "prompt", "script")


def _tool_call(block: Dict[str, Any]) -> ToolCall:
    raw = block.get("input")
    args = raw if isinstance(raw, dict) else {}
    return ToolCall(
        tool_use_id=block.get("id") or "",
        name=block.get("name") or "",
        command=str(args.get("command") or ""),
        file_path=str(args.get("file_path") or ""),
        skill=str(args.get("skill") or ""),
        payload_chars=sum(len(args[key]) for key in _PAYLOAD_KEYS if isinstance(args.get(key), str)),
        input_chars=len(json.dumps(args)),
    )


def _usage(raw: Dict[str, Any]) -> TokenUsage:
    details = raw.get("output_tokens_details") or {}
    return TokenUsage(
        input=raw.get("input_tokens") or 0,
        cache_write=raw.get("cache_creation_input_tokens") or 0,
        cache_read=raw.get("cache_read_input_tokens") or 0,
        output=raw.get("output_tokens") or 0,
        thinking=details.get("thinking_tokens") or 0,
    )


def _dict_blocks(content: Any) -> List[Dict[str, Any]]:
    return [block for block in content if isinstance(block, dict)] if isinstance(content, list) else []


def _assistant_record(entry: Dict[str, Any]) -> AssistantRecord:
    message = entry.get("message") or {}
    blocks = _dict_blocks(message.get("content"))
    return AssistantRecord(
        timestamp=entry.get("timestamp") or "",
        request_id=entry.get("requestId") or message.get("id") or "",
        model=message.get("model") or "",
        usage=_usage(message.get("usage") or {}),
        tools=[_tool_call(block) for block in blocks if block.get("type") == "tool_use"],
        text_chars=sum(len(block.get("text") or "") for block in blocks if block.get("type") == "text"),
        skill=entry.get("attributionSkill") or "",
        effort=str(entry.get("effort") or ""),
    )


def _user_record(entry: Dict[str, Any]) -> UserRecord:
    content = (entry.get("message") or {}).get("content")
    blocks = _dict_blocks(content)
    if isinstance(content, str):
        texts = [content]
    else:
        texts = [block.get("text") or "" for block in blocks if block.get("type") == "text"]
    return UserRecord(
        timestamp=entry.get("timestamp") or "",
        tool_results=[
            (block.get("tool_use_id") or "", text_chars(block.get("content")))
            for block in blocks
            if block.get("type") == "tool_result"
        ],
        text_chars=sum(len(text) for text in texts),
        is_meta=bool(entry.get("isMeta")),
        head=texts[0][:HEAD_CHARS] if texts else "",
    )


def _attachment_record(entry: Dict[str, Any]) -> AttachmentRecord:
    attachment = entry.get("attachment") or {}
    kind = attachment.get("type") or ""
    record = AttachmentRecord(
        timestamp=entry.get("timestamp") or "",
        kind=kind,
        rendered_chars=text_chars(entry.get("rendered")),
        hook_event=attachment.get("hookEvent") or "",
        tool_use_id=attachment.get("toolUseID") or "",
    )
    if kind == AttachmentKind.INSTRUCTIONS:
        record.instruction_files = [
            (item.get("path") or "", text_chars(item.get("content")))
            for item in attachment.get("files") or []
            if isinstance(item, dict)
        ]
    elif kind == AttachmentKind.SKILL_LISTING:
        # Later listings in a session only name skills that were added, so keep full ones only.
        content = attachment.get("content")
        is_full = attachment.get("isInitial", True)
        record.listing_text = content if is_full and isinstance(content, str) else ""
    elif kind == AttachmentKind.PROMPT_SNAPSHOT:
        record.system_prompt_chars = text_chars(attachment.get("systemPrompt"))
    elif kind.startswith("hook"):
        record.content_head = str(attachment.get("content"))[:HEAD_CHARS]
        record.rtk_rewrite = RTK_REWRITE_MARKER in (attachment.get("stdout") or "")
    return record


def _system_record(entry: Dict[str, Any]) -> SystemRecord:
    return SystemRecord(
        timestamp=entry.get("timestamp") or "",
        subtype=entry.get("subtype") or "",
        hook_commands=[
            str(info.get("command") or "") for info in entry.get("hookInfos") or [] if isinstance(info, dict)
        ],
    )


_BUILDERS: Dict[str, Callable[[Dict[str, Any]], Record]] = {
    "assistant": _assistant_record,
    "user": _user_record,
    "attachment": _attachment_record,
    "system": _system_record,
}


def _record_from_line(line: str) -> Optional[Record]:
    try:
        entry = json.loads(line)
    except ValueError:
        return None
    builder = _BUILDERS.get(entry.get("type")) if isinstance(entry, dict) else None
    return builder(entry) if builder else None


def find_transcripts(projects_root: str) -> List[str]:
    return sorted(glob.glob(os.path.join(projects_root, "**", "*.jsonl"), recursive=True))


def parse_transcript(path: str, projects_root: str) -> Transcript:
    parts = os.path.relpath(path, projects_root).split(os.sep)
    records: List[Record] = []
    with open(path, errors="replace") as handle:
        for line in handle:
            record = _record_from_line(line)
            if record is not None:
                records.append(record)
    return Transcript(
        path=os.path.join(*parts),
        project=parts[0] if len(parts) > 1 else "",
        session=parts[1].replace(".jsonl", "") if len(parts) > 1 else parts[0].replace(".jsonl", ""),
        is_subagent="subagents" in parts,
        is_workflow="workflows" in parts,
        records=records,
    )
