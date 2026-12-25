"""What a report needs to run: where the logs are and the sessions loaded from them."""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import List, Optional, Sequence, Union

from usage_analytics import data_paths
from usage_analytics.request_turns import DateWindow, Session, load_sessions


@dataclass
class ReportContext:
    claude_projects: str = data_paths.CLAUDE_PROJECTS
    codex_sessions: Union[data_paths.PathLike, Sequence[data_paths.PathLike]] = data_paths.CODEX_SESSION_DIRS
    rtk_history_db: str = data_paths.RTK_HISTORY_DB
    repos_root: str = data_paths.REPOS_ROOT
    global_claude_md: str = data_paths.GLOBAL_CLAUDE_MD
    window: DateWindow = field(default_factory=DateWindow)
    _sessions: Optional[List[Session]] = None

    @property
    def sessions(self) -> List[Session]:
        """Loaded on first use so reports that only read Codex or RTK logs stay fast."""
        if self._sessions is None:
            self._sessions = load_sessions(self.claude_projects, self.window)
        return self._sessions
