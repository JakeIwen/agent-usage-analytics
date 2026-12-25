"""Default locations of the logs and config files the reports read."""
from __future__ import annotations

import os

HOME = os.path.expanduser("~")
CLAUDE_HOME = os.path.join(HOME, ".claude")
CLAUDE_PROJECTS = os.path.join(CLAUDE_HOME, "projects")
GLOBAL_CLAUDE_MD = os.path.join(CLAUDE_HOME, "CLAUDE.md")
# Codex moves a session's file from the first to the second when it is archived. They are listed in
# this order, so a move during the listing shows the file twice rather than not at all.
CODEX_SESSION_DIRS = (os.path.join(HOME, ".codex", "sessions"), os.path.join(HOME, ".codex", "archived_sessions"))
RTK_HISTORY_DB = os.path.join(HOME, "Library", "Application Support", "rtk", "history.db")
REPOS_ROOT = os.path.join(HOME, "dev")

# Relative directory of cross-agent handoff notes inside a repo.
HANDOFF_DIR = ".agent/handoffs"
INSTRUCTION_FILENAMES = ("AGENTS.md", "CLAUDE.md")


def project_label(project: str) -> str:
    """Shorten a transcript project directory name: -Users-name-dev-scripts -> ~-dev-scripts"""
    home_slug = HOME.replace(os.sep, "-")
    return "~" + project[len(home_slug):] if project.startswith(home_slug) else project
