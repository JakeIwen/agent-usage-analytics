"""Find the history a Codex rollout continues, and the part of it replayed at its start."""
from __future__ import annotations

import glob
import json
import os
from collections import defaultdict
from dataclasses import asdict, dataclass, field
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple, Union

from usage_analytics.data_paths import PathLike, root_paths
from usage_analytics.date_buckets import parse_utc, utc_text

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
    # Set when its history stays in another rollout: the thread to read it from, and the ordinal it
    # stops before (None if not logged). Ordinals number the log lines of a thread across its files.
    # After a resume in a new file, the thread is this same session.
    history_id: Optional[str] = None
    history_end: Optional[int] = 0
    events: List[Dict[str, Any]] = field(default_factory=list)

    @property
    def continues_history(self) -> bool:
        """Whether its cumulative counters can open with another rollout's usage in them."""
        return self.history_id is not None or bool(self.parent_id)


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
                base = payload.get("history_base")
                if isinstance(base, dict):
                    rollout.history_id = str(base.get("thread_id") or "")
                    end = base.get("end_ordinal_exclusive")
                    rollout.history_end = end if isinstance(end, int) else None
            elif payload.get("type") == "token_count":
                rollout.events.append({"timestamp": entry.get("timestamp") or "", "ordinal": entry.get("ordinal"),
                                       **payload})
    # A self-reference is not evidence that another rollout's history was copied.
    if rollout.parent_id == rollout.session_id:
        rollout.parent_id = ""
    return rollout


def _usage_identity(rollout: CodexRollout) -> List[Tuple[Any, ...]]:
    """Per usage event, the time and the counts that get reported: what a copy must share.

    Not limit readings, ordinals or other fields, which can differ between copies.
    """
    identity = []
    for event in rollout.events:
        info = event.get("info") or {}
        counts = tuple((info.get(usage) or {}).get(key) or 0
                       for usage in ("total_token_usage", "last_token_usage") for key in TOKEN_FIELDS)
        if any(counts):
            identity.append((event["timestamp"], *counts))
    return identity


def _without_copies(rollouts: Sequence[CodexRollout]) -> List[CodexRollout]:
    """Drop a rollout if the usage events of another one of the same session begin with all of its own.

    One session can own several files, so the id alone does not make a copy. A file without usage
    stays: it counts nothing, but can link a session's history together.
    """
    by_session: Dict[str, List[CodexRollout]] = defaultdict(list)
    for rollout in rollouts:
        by_session[rollout.session_id].append(rollout)
    copies = set()
    for session_id, files in by_session.items():
        if not session_id or len(files) == 1:
            continue
        # The longest is kept; between equal ones the content decides, never the path.
        ranked = sorted(((_usage_identity(file), file) for file in files), key=lambda pair: (
            -len(pair[0]), -len(pair[1].events), json.dumps(asdict(pair[1]), sort_keys=True)))
        kept: List[List[Tuple[Any, ...]]] = []
        for identity, file in ranked:
            if identity and any(longer[:len(identity)] == identity for longer in kept):
                copies.add(id(file))
            else:
                kept.append(identity)
    return [rollout for rollout in rollouts if id(rollout) not in copies]


def read_rollouts(directories: Union[PathLike, Sequence[PathLike]]) -> List[CodexRollout]:
    """Every rollout under one directory or several, once, however many of them hold a copy."""
    paths = {path for directory in root_paths(directories)
             for path in glob.glob(os.path.join(directory, "**", "*.jsonl"), recursive=True)}
    return _without_copies([read_rollout_data(path) for path in sorted(paths)])


def _amounts(usage: Dict[str, int]) -> Tuple[int, ...]:
    """Usage as comparable values: Codex versions differ in which zero fields they log."""
    return tuple(usage.get(key) or 0 for key in REPLAY_FIELDS)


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
        signature = _amounts(usage)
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


def _is_before(event: Dict[str, Any], continuation: CodexRollout) -> bool:
    """Whether an event of the thread `continuation` refers to comes before the point it goes on from."""
    if isinstance(event["ordinal"], int) and continuation.history_end is not None:
        return event["ordinal"] < continuation.history_end
    logged, started = parse_utc(event["timestamp"]), parse_utc(continuation.forked_at)
    return logged is None or started is None or logged <= started


def _starts_before(file: CodexRollout, continuation: CodexRollout) -> bool:
    """Whether a file of the thread `continuation` refers to can hold what it goes on from."""
    if file.history_end is not None and continuation.history_end is not None:
        return file.history_end < continuation.history_end
    # Without the line number, the thread's first file comes before any resume, and resumes go by time.
    return file.history_id is None or "" < utc_text(file.forked_at) < utc_text(continuation.forked_at)


def _counter(event: Dict[str, Any]) -> Tuple[int, ...]:
    return _amounts((event.get("info") or {}).get("total_token_usage") or {})


def _replayed(child: CodexRollout, history: List[Dict[str, Any]]) -> int:
    """How many of the child's leading events repeat `history`, up to the time of the fork.

    A replay can leave out some of the parent's requests. After such a gap the counter must match
    too, since a request of the child's own can have the size of one of the parent's.
    """
    prefix = []
    forked_at = parse_utc(child.forked_at)
    for index, signature in _requests(history):
        timestamp = parse_utc(history[index]["timestamp"])
        # Parent turns after the fork cannot mask the child's own requests.
        if forked_at is not None and timestamp is not None and timestamp > forked_at:
            break
        prefix.append((signature, _counter(history[index])))
    end = 0
    position = 0
    for index, signature in _requests(child.events):
        counter = _counter(child.events[index])
        if position == len(prefix) or signature != prefix[position][0]:
            later = range(position + 1, len(prefix)) if position and any(counter) else ()
            position = next((place for place in later if prefix[place] == (signature, counter)), -1)
            if position < 0:
                break
        position += 1
        end = index + 1
    return end


class RolloutLineage:
    """The rollouts by session, to follow a session's history across the files that hold it."""

    def __init__(self, rollouts: Iterable[CodexRollout]) -> None:
        self._files: Dict[str, List[CodexRollout]] = defaultdict(list)
        for rollout in rollouts:
            if rollout.session_id:
                self._files[rollout.session_id].append(rollout)
        for files in self._files.values():
            if len(files) > 1:  # a resumed session; ordered by content, so that file names never decide
                files.sort(key=lambda file: (utc_text(file.forked_at), file.history_end or 0,
                                             json.dumps(file.events, sort_keys=True)))

    def _history(self, rollout: CodexRollout) -> List[Dict[str, Any]]:
        """The usage events of a session up to the end of one of its files, oldest first."""
        parts = [rollout.events]
        followed = [rollout]
        while True:
            earlier = [file for file in self._files.get(rollout.history_id or "", [])
                       if _starts_before(file, rollout) and not any(file is done for done in followed)]
            if not earlier:
                return [event for part in reversed(parts) for event in part]
            parts.append([event for event in earlier[-1].events if _is_before(event, rollout)])
            rollout = earlier[-1]
            followed.append(rollout)

    def replay_end(self, child: CodexRollout) -> int:
        """Return the event index after the replay, or zero when none is established."""
        if not child.parent_id:
            return 0
        # Once anchored, stop at the first request the parent did not make, even in a dense burst.
        anchored = max((_replayed(child, self._history(file)) for file in self._files.get(child.parent_id, [])),
                       default=0)
        return anchored or _rewritten_burst_end(child.events)
