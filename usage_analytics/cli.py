"""Command line entry: python3 -m usage_analytics <report> [options]"""
from __future__ import annotations

import argparse
from typing import Callable, Dict, List, Optional

from usage_analytics import data_paths
from usage_analytics.reports import (
    calibration,
    codex,
    composition,
    context_growth,
    handoffs,
    instructions,
    rtk,
    skills,
    stop_hooks,
    totals,
)
from usage_analytics.reports.context import ReportContext
from usage_analytics.request_turns import DateWindow

ALL_REPORTS = "all"
REPORTS: Dict[str, Callable[[ReportContext], str]] = {
    "totals": totals.render,
    "growth": context_growth.render,
    "composition": composition.render,
    "instructions": instructions.render,
    "skills": skills.render,
    "handoffs": handoffs.render,
    "stop-hooks": stop_hooks.render,
    "rtk": rtk.render,
    "codex": codex.render,
    "calibration": calibration.render,
}


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python3 -m usage_analytics",
        description="Read-only token-usage reports over Claude Code, Codex and RTK logs.",
    )
    parser.add_argument("report", choices=[*REPORTS, ALL_REPORTS])
    parser.add_argument("--since", default="", metavar="YYYY-MM-DD", help="first UTC day to include")
    parser.add_argument("--until", default="", metavar="YYYY-MM-DD", help="last UTC day to include")
    parser.add_argument("--claude-projects", default=data_paths.CLAUDE_PROJECTS, metavar="DIR")
    parser.add_argument("--codex-sessions", action="append", type=data_paths.root_path, metavar="DIR",
                        help="read this directory instead of the active and archived sessions; repeat for several")
    parser.add_argument("--rtk-history-db", default=data_paths.RTK_HISTORY_DB, metavar="FILE")
    parser.add_argument("--repos-root", default=data_paths.REPOS_ROOT, metavar="DIR")
    return parser


def main(argv: Optional[List[str]] = None) -> int:
    args = build_parser().parse_args(argv)
    context = ReportContext(
        claude_projects=args.claude_projects,
        codex_sessions=args.codex_sessions or data_paths.CODEX_SESSION_DIRS,
        rtk_history_db=args.rtk_history_db,
        repos_root=args.repos_root,
        window=DateWindow(since=args.since, until=args.until),
    )
    names = list(REPORTS) if args.report == ALL_REPORTS else [args.report]
    for name in names:
        print(REPORTS[name](context))
    return 0
