"""Identify the leading usage history replayed into a forked Codex rollout."""
from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Tuple

from usage_analytics.date_buckets import parse_utc

TOKEN_COUNT_MARKER = '"token_count"'
SESSION_META_MARKER = '"session_meta"'
TOKEN_FIELDS = ("input_tokens", "cached_input_tokens", "output_tokens", "reasoning_output_tokens")
REPLAY_FIELDS = TOKEN_FIELDS + ("cache_write_input_tokens", "total_tokens")
REWRITTEN_BURST_PAUSE_SECONDS = 1.0


@dataclass
class CodexRollout:
    session_id: str = ""
    parent_id: str = ""
    forked_at: str = ""
    # Its history is in another rollout, which it names instead of replaying. After a resume that can
    # be an earlier file with this same session id.
    refers_to_history: bool = False
    events: List[Dict[str, Any]] = field(default_factory=list)

    @property
    def continues_history(self) -> bool:
        """Whether its cumulative counters can open with another rollout's usage in them."""
        return self.refers_to_history or bool(self.parent_id)


def read_rollout_data(path: str) -> CodexRollout:
    """Parse only usage and the first session metadata record, not transcript bodies."""
    rollout = CodexRollout()
    have_metadata = False
    with open(path, errors="replace") as handle:
        for line in handle:
            if TOKEN_COUNT_MARKER not in line and (have_metadata or SESSION_META_MARKER not in line):
                continue
            try:
                entry = json.loads(line)
            except ValueError:
                continue
            if not isinstance(entry, dict):
                continue
            payload = entry.get("payload") or entry
            if not isinstance(payload, dict):
                continue
            if entry.get("type") == "session_meta" and not have_metadata:
                have_metadata = True
                rollout.session_id = payload.get("id") or ""
                source = payload.get("source")
                subagent = source.get("subagent") if isinstance(source, dict) else None
                spawn = subagent.get("thread_spawn") if isinstance(subagent, dict) else None
                parent_id = payload.get("forked_from_id")
                if not isinstance(parent_id, str):
                    parent_id = spawn.get("parent_thread_id") if isinstance(spawn, dict) else None
                rollout.parent_id = parent_id if isinstance(parent_id, str) else ""
                rollout.forked_at = entry.get("timestamp") or ""
                rollout.refers_to_history = isinstance(payload.get("history_base"), dict)
            elif payload.get("type") == "token_count":
                rollout.events.append({"timestamp": entry.get("timestamp") or "", **payload})
    # A self-reference is not evidence that another rollout's history was copied.
    if rollout.parent_id == rollout.session_id:
        rollout.parent_id = ""
    return rollout


def _requests(events: List[Dict[str, Any]]) -> List[Tuple[int, Tuple[int, ...]]]:
    """Match per-request counters, suppressing repeated cumulative snapshots."""
    requests = []
    previous: Dict[str, int] = {}
    for index, event in enumerate(events):
        info = event.get("info") or {}
        total = info.get("total_token_usage") or {}
        if total and total == previous:
            continue
        usage = info.get("last_token_usage")
        if usage is None:
            usage = {key: max(0, (total.get(key) or 0) - (previous.get(key) or 0)) for key in REPLAY_FIELDS}
        if total:
            previous = total
        signature = tuple(usage.get(key) or 0 for key in REPLAY_FIELDS)
        if any(signature):
            requests.append((index, signature))
    return requests


def _rewritten_burst_end(events: List[Dict[str, Any]]) -> int:
    """Fallback for unavailable or unanchored parents, following ccusage's dense burst."""
    timed = [(index, parse_utc(event["timestamp"])) for index, event in enumerate(events)
             if (event.get("info") or {}).get("total_token_usage")
             or (event.get("info") or {}).get("last_token_usage")]
    timed = [(index, timestamp) for index, timestamp in timed if timestamp is not None]
    if len(timed) < 2:
        return 0
    pause = (timed[1][1] - timed[0][1]).total_seconds()
    if not 0 <= pause <= REWRITTEN_BURST_PAUSE_SECONDS:
        return 0
    # Detect from the first two timestamped records, including duplicate snapshots,
    # but stop skipping at any unparseable usage timestamp.
    end = 0
    previous = timed[0][1]
    for index, event in enumerate(events):
        info = event.get("info") or {}
        if not info.get("total_token_usage") and not info.get("last_token_usage"):
            continue
        timestamp = parse_utc(event["timestamp"])
        if timestamp is None or not 0 <= (timestamp - previous).total_seconds() <= REWRITTEN_BURST_PAUSE_SECONDS:
            break
        end, previous = index + 1, timestamp
    return end


def replay_end(child: CodexRollout, parent: Optional[CodexRollout]) -> int:
    """Return the event index after the replay, or zero when none is established."""
    if not child.parent_id:
        return 0
    prefix = []
    forked_at = parse_utc(child.forked_at)
    if parent is not None:
        for index, signature in _requests(parent.events):
            timestamp = parse_utc(parent.events[index]["timestamp"])
            # Parent turns after the fork cannot mask the child's own requests.
            if forked_at is not None and timestamp is not None and timestamp > forked_at:
                break
            prefix.append(signature)
    matched = 0
    end = 0
    for index, signature in _requests(child.events):
        if matched == len(prefix) or signature != prefix[matched]:
            break
        matched += 1
        end = index + 1
    # Once anchored, stop permanently at the first mismatch, even in a dense burst.
    return end if matched else _rewritten_burst_end(child.events)
