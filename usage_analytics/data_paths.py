"""Default locations of the logs and config files the reports read."""
from __future__ import annotations

import os
from typing import List, Sequence, Union

PathLike = Union[str, "os.PathLike[str]"]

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


def root_path(root: PathLike) -> str:
    """One directory to search. An empty name is refused: a search from it would read other files."""
    if not isinstance(root, (str, os.PathLike)):
        raise TypeError(f"a log directory must be a string or a path, not {type(root).__name__}")
    path = os.fspath(root)
    if not isinstance(path, str) or not path:
        raise ValueError("a log directory needs a name")
    return path


def root_paths(roots: Union[PathLike, Sequence[PathLike]]) -> List[str]:
    """The directories to search. One given alone counts as one, not as its characters."""
    paths = [root_path(root) for root in ([roots] if isinstance(roots, (str, os.PathLike)) else roots)]
    if not paths:
        raise ValueError("no log directory given")
    return paths
