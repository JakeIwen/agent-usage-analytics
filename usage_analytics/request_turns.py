"""Turns transcript records into one entry per API request, with what was added to context before it."""
from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from typing import Dict, Iterable, Iterator, List, Optional, Set, Tuple

from usage_analytics.date_buckets import utc_day, utc_text
from usage_analytics.model_names import SYNTHETIC_MODEL
from usage_analytics.transcript_records import (
    AssistantRecord,
    AttachmentKind,
    AttachmentRecord,
    Record,
    SystemRecord,
    SystemSubtype,
    TokenUsage,
    ToolCall,
    Transcript,
    UserRecord,
    find_transcripts,
    parse_transcript,
)


MIN_WORKING_REQUESTS = 5


class ItemOrigin(str, Enum):
    TOOL_RESULT = "tool result"
    USER_TEXT = "user text"
    INJECTED_TEXT = "injected text"  # user-role text the harness wrote (skill bodies, command output)
    ATTACHMENT = "attachment"


@dataclass
class ContextItem:
    """One piece of content that entered the context between two requests."""

    origin: ItemOrigin
    chars: int
    tool: Optional[ToolCall] = None
    rtk_rewritten: bool = False
    head: str = ""
    attachment: Optional[AttachmentRecord] = None


@dataclass
class Turn:
    """One API request and the content added since the previous one."""

    request_id: str  # shared by the copies of a request in resumed and forked sessions
    model: str
    timestamp: str
    usage: TokenUsage
    added: List[ContextItem]
    counted: bool  # see CountingRule; an uncounted turn still adds content that later turns re-read
    is_copy: bool = False  # True where another transcript, or an earlier line, holds the original
    tools: List[ToolCall] = field(default_factory=list)


@dataclass
class Session:
    transcript: Transcript
    turns: List[Turn]
    compaction_points: List[int]  # turn indexes where earlier context was replaced by a summary
    stop_hook_runs: List[SystemRecord] = field(default_factory=list)  # counted ones only

    @property
    def is_subagent(self) -> bool:
        return self.transcript.is_subagent


@dataclass(frozen=True)
class DateWindow:
    """Inclusive UTC date range, YYYY-MM-DD; an empty bound is open.

    An event with no readable timestamp is inside only when both bounds are open.
    """

    since: str = ""
    until: str = ""

    def contains(self, timestamp: str) -> bool:
        if not self.since and not self.until:
            return True
        day = utc_day(timestamp)
        return bool(day) and self.since <= day and (not self.until or day <= self.until)


def _counted_event_id(record: Record, transcript: Transcript, index: int) -> str:
    """Identity of a request or Stop-hook run, or "" for a record that is neither.

    One without an id cannot be matched to a copy, so its place in the file makes it unique.
    """
    if isinstance(record, AssistantRecord) and record.model != SYNTHETIC_MODEL:
        own_id = record.request_id
    elif isinstance(record, SystemRecord) and record.subtype == SystemSubtype.STOP_HOOK_SUMMARY:
        own_id = record.uuid
    else:
        return ""
    return own_id or f"{transcript.path}#{index}"


class CountingRule:
    """The one definition of "counted": the original of an event, dated inside the window.

    Resumed and forked sessions copy earlier lines, usually with their ids and timestamps, into a
    new file. The original is the earliest; between equal timestamps, one not marked as a forked
    copy, then the one with less before it, then the one in the shorter transcript (a session that
    was continued ends where its copy goes on). The path only settles what is left.
    """

    def __init__(self, transcripts: Iterable[Transcript], window: DateWindow = DateWindow()):
        self._window = window
        best: Dict[str, Tuple] = {}
        for transcript in transcripts:
            in_file: Set[str] = set()
            for index, record in enumerate(transcript.records):
                event_id = _counted_event_id(record, transcript, index)
                if not event_id or event_id in in_file:
                    continue
                in_file.add(event_id)
                moment = utc_text(record.timestamp)
                rank = (not moment, moment, record.is_forked_copy, index, len(transcript.records), transcript.path)
                if event_id not in best or rank < best[event_id]:
                    best[event_id] = rank
        self._originals = {event_id: (rank[-1], rank[3]) for event_id, rank in best.items()}

    def is_original(self, event_id: str, transcript: Transcript, index: int) -> bool:
        return self._originals[event_id] == (transcript.path, index)

    def counts(self, event_id: str, transcript: Transcript, index: int) -> bool:
        return self.is_original(event_id, transcript, index) and self._window.contains(
            transcript.records[index].timestamp
        )


class _SessionBuilder:
    def __init__(self, transcript: Transcript, rule: CountingRule, rtk_tool_ids: Set[str]):
        self.turns: List[Turn] = []
        self.compaction_points: List[int] = []
        self.stop_hook_runs: List[SystemRecord] = []
        self._transcript = transcript
        self._rule = rule
        self._rtk_tool_ids = rtk_tool_ids
        self._pending: List[ContextItem] = []
        self._tools: Dict[str, ToolCall] = {}

    def add(self, index: int, record: Record) -> None:
        if isinstance(record, AssistantRecord):
            self._assistant(index, record)
        elif isinstance(record, UserRecord):
            self._user(record)
        elif isinstance(record, AttachmentRecord):
            self._attachment(record)
        elif record.subtype == SystemSubtype.COMPACT_BOUNDARY:
            self.compaction_points.append(len(self.turns))
        elif record.subtype == SystemSubtype.STOP_HOOK_SUMMARY:
            if self._rule.counts(_counted_event_id(record, self._transcript, index), self._transcript, index):
                self.stop_hook_runs.append(record)

    def _assistant(self, index: int, record: AssistantRecord) -> None:
        event_id = _counted_event_id(record, self._transcript, index)
        if not event_id:
            return
        current = self.turns[-1] if self.turns else None
        if current is None or current.request_id != event_id:
            current = Turn(
                request_id=event_id,
                model=record.model,
                timestamp=record.timestamp,
                usage=record.usage,
                added=self._pending,
                counted=self._rule.counts(event_id, self._transcript, index),
                is_copy=not self._rule.is_original(event_id, self._transcript, index),
            )
            self._pending = []
            self.turns.append(current)
        elif record.usage.output > current.usage.output:
            # A response is written as several lines. Early ones can carry placeholder usage
            # (all input uncached, no output), so take the whole usage of the line with the
            # most output rather than a per-field maximum, which would double count input.
            current.usage = record.usage
        for tool in record.tools:
            if tool.tool_use_id not in self._tools:
                self._tools[tool.tool_use_id] = tool
                current.tools.append(tool)

    def _user(self, record: UserRecord) -> None:
        for tool_use_id, chars in record.tool_results:
            self._pending.append(
                ContextItem(
                    origin=ItemOrigin.TOOL_RESULT,
                    chars=chars,
                    tool=self._tools.get(tool_use_id),
                    rtk_rewritten=tool_use_id in self._rtk_tool_ids,
                )
            )
        if record.text_chars:
            origin = ItemOrigin.INJECTED_TEXT if record.is_meta else ItemOrigin.USER_TEXT
            self._pending.append(ContextItem(origin=origin, chars=record.text_chars, head=record.head))

    def _attachment(self, record: AttachmentRecord) -> None:
        # The system prompt snapshot is not "rendered" but is sent with every request.
        if record.rendered_chars or record.kind == AttachmentKind.PROMPT_SNAPSHOT:
            self._pending.append(
                ContextItem(origin=ItemOrigin.ATTACHMENT, chars=record.rendered_chars, attachment=record)
            )


def build_session(transcript: Transcript, rule: CountingRule) -> Session:
    rtk_tool_ids = {
        record.tool_use_id
        for record in transcript.records
        if isinstance(record, AttachmentRecord) and record.rtk_rewrite
    }
    builder = _SessionBuilder(transcript, rule, rtk_tool_ids)
    for index, record in enumerate(transcript.records):
        builder.add(index, record)
    return Session(
        transcript=transcript,
        turns=builder.turns,
        compaction_points=builder.compaction_points,
        stop_hook_runs=builder.stop_hook_runs,
    )


def load_sessions(projects_root: str, window: DateWindow = DateWindow()) -> List[Session]:
    transcripts = [parse_transcript(path, projects_root) for path in find_transcripts(projects_root)]
    rule = CountingRule(transcripts, window)
    return [build_session(transcript, rule) for transcript in transcripts]


def latest_working_session(sessions: Iterable[Session]) -> Optional[Session]:
    """The most recently started main session that did real work, for 'what is loaded today' tables.

    One-shot runs are skipped because they start in throwaway directories with unusual config.
    The date range is ignored on purpose: these tables show current setup, beside files on disk.
    """
    candidates = [
        session for session in sessions if not session.is_subagent and len(session.turns) >= MIN_WORKING_REQUESTS
    ]
    return max(candidates, key=lambda session: utc_text(session.turns[0].timestamp), default=None)


def counted_turns(sessions: Iterable[Session]) -> Iterator[Tuple[Session, Turn]]:
    for session in sessions:
        for turn in session.turns:
            if turn.counted:
                yield session, turn
