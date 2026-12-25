"""Stop hooks report: how often Stop hooks run, how often one blocks, and what the extra turns cost."""
from __future__ import annotations

import os
from collections import Counter
from dataclasses import dataclass
from typing import Dict, List, Sequence, Tuple

from usage_analytics.data_paths import project_label
from usage_analytics.date_buckets import NO_DATE, utc_text
from usage_analytics.reports.context import ReportContext
from usage_analytics.request_turns import ItemOrigin, Session
from usage_analytics.text_report import section, table, tokens
from usage_analytics.transcript_records import AttachmentKind


@dataclass
class StopHookBlock:
    timestamp: str
    project: str
    feedback_chars: int
    counted: bool = False  # False for a block before the date range whose extra requests reach into it
    extra_requests: int = 0
    input_side: int = 0
    output: int = 0


def stop_hook_runs(sessions: Sequence[Session]) -> Counter:
    """Runs per hook script, plus the number of stops under the key 'stops'."""
    runs: Counter = Counter()
    for session in sessions:
        for record in session.stop_hook_runs:
            runs["stops"] += 1
            for command in record.hook_commands:
                runs[os.path.basename(command.split()[-1]) if command.split() else command] += 1
    return runs


def _is_block(item) -> bool:
    return item.attachment is not None and item.attachment.kind == AttachmentKind.HOOK_BLOCKING_ERROR


def _starts_new_prompt(turn) -> bool:
    return any(item.origin == ItemOrigin.USER_TEXT for item in turn.added)


def stop_hook_blocks(sessions: Sequence[Session]) -> List[StopHookBlock]:
    """Each time a hook refused the stop, with the counted requests made before the user's next prompt.

    A block belongs to the request that carried its feedback, and each extra request to its own day,
    so a block from before the range is included if it caused requests inside it. Copies of a block in
    resumed and forked sessions are one block, charged with the requests that followed in every copy.
    """
    blocks: Dict[Tuple[str, int], StopHookBlock] = {}
    for session in sessions:
        turns = session.turns
        for index, turn in enumerate(turns):
            for position, item in enumerate(turn.added):
                if not _is_block(item):
                    continue
                end = index + 1
                while end < len(turns) and not _starts_new_prompt(turns[end]):
                    end += 1
                followers = [later for later in turns[index:end] if later.counted]
                block = blocks.setdefault((turn.request_id, position), StopHookBlock("", "", 0))
                if not turn.is_copy:
                    block.timestamp = turn.timestamp
                    block.project = project_label(session.transcript.project)
                    block.feedback_chars = item.chars
                    block.counted = turn.counted
                block.extra_requests += len(followers)
                block.input_side += sum(later.usage.context for later in followers)
                block.output += sum(later.usage.output for later in followers)
    return [block for block in blocks.values() if block.counted or block.extra_requests]


def _summary(blocks: Sequence[StopHookBlock]) -> str:
    earlier = [block for block in blocks if not block.counted]
    lines = [
        f"Blocked stops: {len(blocks) - len(earlier)}, causing {sum(block.extra_requests for block in blocks)} "
        f"extra requests and {tokens(sum(block.input_side for block in blocks))} input tokens"
    ]
    if earlier:
        lines.append(
            f"Of those, {sum(block.extra_requests for block in earlier)} extra requests and "
            f"{tokens(sum(block.input_side for block in earlier))} input tokens follow {len(earlier)} stops "
            "blocked before this range"
        )
    return "\n".join(lines)


def render(context: ReportContext) -> str:
    runs = stop_hook_runs(context.sessions)
    blocks = stop_hook_blocks(context.sessions)
    run_rows = [[name, count] for name, count in runs.most_common() if name != "stops"]
    block_rows = [
        [utc_text(block.timestamp)[:16] or NO_DATE, block.project, block.feedback_chars, block.extra_requests,
         tokens(block.input_side), tokens(block.output)]
        for block in blocks
    ]
    return section(
        "Stop hooks",
        f"Stops with hooks: {runs['stops']}",
        table(["hook script", "runs"], run_rows),
        "",
        _summary(blocks),
        table(["blocked at", "project", "feedback chars", "extra requests", "input", "output"], block_rows),
    )
