import os
import sqlite3

from tests.transcript_fixtures import TranscriptCase, assistant, attachment, prompt, tool_result, tool_use
from usage_analytics.reports import rtk as report_rtk
from usage_analytics.reports.context import ReportContext
from usage_analytics.reports.rtk import (
    CAP_TOKENS,
    CATEGORY_CHECKS,
    CATEGORY_FILES,
    CATEGORY_OTHER,
    bypass_stats,
    capped_saving,
    category_totals,
    read_history,
)


class RtkReportTest(TranscriptCase):
    def write_history(self, rows) -> str:
        path = os.path.join(self.root, "history.db")
        connection = sqlite3.connect(path)
        connection.execute(
            "create table commands (id integer primary key, timestamp text, original_cmd text, rtk_cmd text, "
            "input_tokens integer, output_tokens integer, saved_tokens integer, savings_pct real)"
        )
        connection.executemany(
            "insert into commands (timestamp, original_cmd, rtk_cmd, input_tokens, output_tokens, saved_tokens, "
            "savings_pct) values (?, ?, ?, ?, ?, ?, 0)",
            rows,
        )
        connection.commit()
        connection.close()
        return path

    def test_saving_is_limited_to_output_that_could_have_reached_the_model(self):
        path = self.write_history([
            ("2026-10-01T00:00:00+00:00", "grep -rn x big.log", "rtk grep", 1_000_000, 500, 999_500),
            ("2026-10-01T00:01:00+00:00", "vitest run", "rtk vitest run", 4_000, 400, 3_600),
            ("2026-10-01T00:02:00+00:00", "python3 job.py", "python3 job.py", 300, 300, 0),
        ])
        grep, vitest, script = read_history(path)
        self.assertEqual(capped_saving(grep), CAP_TOKENS - 500)
        self.assertEqual(capped_saving(vitest), 3_600)
        totals = category_totals([grep, vitest, script])
        self.assertEqual(totals[CATEGORY_FILES].claimed, 999_500)
        self.assertEqual(totals[CATEGORY_CHECKS].capped, 3_600)
        self.assertEqual(totals[CATEGORY_OTHER].unchanged, 1)
        text = report_rtk.render(ReportContext(claude_projects=self.root, rtk_history_db=path))
        self.assertIn("Commands with raw output over the cap: 1", text)

    def test_proxy_calls_that_repeat_a_filtered_command_are_counted_as_reruns(self):
        self.write("proj/s1.jsonl", [
            prompt("check"),
            assistant("r1", tools=[tool_use("t1", "Bash", command="git diff src/app.py")]),
            attachment("hook_success", toolUseID="t1", stdout="RTK auto-rewrite"),
            tool_result("t1", "compact diff"),
            assistant("r2", tools=[tool_use("t2", "Bash", command="rtk proxy git diff src/app.py")]),
            tool_result("t2", "full diff"),
            assistant("r3", tools=[tool_use("t3", "Bash", command="cd repo && rtk proxy /opt/bin/rg -n todo")]),
        ])
        stats = bypass_stats(self.load())
        self.assertEqual((stats.bash_calls, stats.rewritten), (3, 1))
        self.assertEqual((stats.proxy_calls, stats.proxy_first, stats.reruns), (2, 1, 1))
        self.assertEqual(dict(stats.verbs), {"git": 1, "rg": 1})
