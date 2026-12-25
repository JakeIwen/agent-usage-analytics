"""Builders for synthetic Claude Code transcript lines, shared by the tests."""
from __future__ import annotations

import contextlib
import io
import json
import os
import re
import shutil
import tempfile
import unittest
from typing import Any, Dict, Iterable, List, Sequence, Tuple

from usage_analytics import cli
from usage_analytics.request_turns import DateWindow, Session, load_sessions

OPUS = "claude-opus-5-5"
ASTRA = "claude-gpt-6-astra"
DAY_ONE = "2026-10-01T00:00:00Z"


def assistant(
    request_id: str,
    *,
    model: str = OPUS,
    context: Tuple[int, int, int] = (0, 0, 0),
    output: int = 0,
    thinking: int = 0,
    tools: Sequence[Dict[str, Any]] = (),
    timestamp: str = DAY_ONE,
) -> Dict[str, Any]:
    """`context` is (uncached input, cache write, cache read)."""
    uncached, cache_write, cache_read = context
    usage = {
        "input_tokens": uncached,
        "cache_creation_input_tokens": cache_write,
        "cache_read_input_tokens": cache_read,
        "output_tokens": output,
        "output_tokens_details": {"thinking_tokens": thinking},
    }
    message = {"model": model, "content": list(tools), "usage": usage}
    return {"type": "assistant", "timestamp": timestamp, "requestId": request_id, "message": message}


def tool_use(tool_use_id: str, name: str, **arguments: Any) -> Dict[str, Any]:
    return {"type": "tool_use", "id": tool_use_id, "name": name, "input": arguments}


def tool_result(tool_use_id: str, text: str) -> Dict[str, Any]:
    block = {"type": "tool_result", "tool_use_id": tool_use_id, "content": text}
    return {"type": "user", "timestamp": DAY_ONE, "message": {"content": [block]}}


def prompt(text: str, *, meta: bool = False) -> Dict[str, Any]:
    return {"type": "user", "timestamp": DAY_ONE, "isMeta": meta, "message": {"content": text}}


def attachment(kind: str, *, rendered: str = "", **fields: Any) -> Dict[str, Any]:
    body = {"type": kind, **fields}
    return {"type": "attachment", "timestamp": DAY_ONE, "rendered": rendered, "attachment": body}


def system(subtype: str, **fields: Any) -> Dict[str, Any]:
    return {"type": "system", "timestamp": DAY_ONE, "subtype": subtype, **fields}


class TranscriptCase(unittest.TestCase):
    """Test case with a temporary projects root to write transcripts into."""

    def setUp(self) -> None:
        self.root = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.root)

    def write(self, relative_path: str, entries: Iterable[Dict[str, Any]]) -> str:
        path = os.path.join(self.root, relative_path)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w") as handle:
            for entry in entries:
                handle.write(json.dumps(entry) + "\n")
        return path

    def load(self, window: DateWindow = DateWindow()) -> List[Session]:
        return load_sessions(self.root, window)

    def codex_roots(self) -> List[str]:
        return [self.root]

    def report(self, name: str, *options: str) -> str:
        """What the command line prints for one report over the files under the root."""
        paths = ["--claude-projects", self.root,
                 *(option for root in self.codex_roots() for option in ("--codex-sessions", root)),
                 "--rtk-history-db", os.path.join(self.root, "history.db"), "--repos-root", self.root]
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            self.assertEqual(cli.main([name, *options, *paths]), 0)
        return output.getvalue()

    def row(self, text: str, label: str) -> List[str]:
        """The cells after `label` in the one table row that starts with it."""
        (line,) = [line for line in text.splitlines() if line.startswith(label + "  ")]
        return re.split(r" {2,}", line[len(label):].strip())
