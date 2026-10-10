"""Default locations of the logs and config files the reports read."""
from __future__ import annotations

import os

HOME = os.path.expanduser("~")
CLAUDE_HOME = os.path.join(HOME, ".claude")
CLAUDE_PROJECTS = os.path.join(CLAUDE_HOME, "projects")
GLOBAL_CLAUDE_MD = os.path.join(CLAUDE_HOME, "CLAUDE.md")
CODEX_SESSIONS = os.path.join(HOME, ".codex", "sessions")
RTK_HISTORY_DB = os.path.join(HOME, "Library", "Application Support", "rtk", "history.db")
REPOS_ROOT = os.path.join(HOME, "dev")

# Relative directory of cross-agent handoff notes inside a repo.
HANDOFF_DIR = ".agent/handoffs"
INSTRUCTION_FILENAMES = ("AGENTS.md", "CLAUDE.md")


def project_label(project: str) -> str:
    """Shorten a transcript project directory name: -Users-name-dev-scripts -> ~-dev-scripts"""
    home_slug = HOME.replace(os.sep, "-")
    return "~" + project[len(home_slug):] if project.startswith(home_slug) else project
