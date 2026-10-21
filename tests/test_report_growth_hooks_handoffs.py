from tests.transcript_fixtures import TranscriptCase, assistant, attachment, prompt, system, tool_result, tool_use
from usage_analytics.reports import context_growth as report_context_growth
from usage_analytics.reports import handoffs as report_handoffs
from usage_analytics.reports import stop_hooks as report_stop_hooks
from usage_analytics.reports.context import ReportContext
from usage_analytics.reports.context_growth import (
    MISS_IDLE_OVER_LIFETIME,
    band_label,
    cache_misses,
    thinking_totals,
)
from usage_analytics.reports.handoffs import handoff_activity
from usage_analytics.reports.stop_hooks import stop_hook_blocks, stop_hook_runs
from usage_analytics.text_report import table, tokens
from usage_analytics.usage_groups import UsageGroup


class ContextGrowthTest(TranscriptCase):
    def test_resuming_after_the_cache_expired_is_a_miss_that_resends_the_context(self):
        self.write("proj/s1.jsonl", [
            prompt("start"),
            assistant("r1", context=(0, 60_000, 0), output=500, thinking=200, timestamp="2026-10-01T00:00:00Z"),
            prompt("continue"),
            assistant("r2", context=(0, 1_000, 60_500), output=100, timestamp="2026-10-01T00:10:00Z"),
            prompt("back after lunch"),
            assistant("r3", context=(10, 62_000, 0), output=100, timestamp="2026-10-01T03:00:00Z"),
        ])
        sessions = self.load()
        misses = cache_misses(sessions)[UsageGroup.CLAUDE_MAIN]
        self.assertEqual(list(misses), [MISS_IDLE_OVER_LIFETIME])
        self.assertEqual((misses[MISS_IDLE_OVER_LIFETIME].requests, misses[MISS_IDLE_OVER_LIFETIME].input_side),
                         (1, 62_010))
        self.assertEqual(thinking_totals(sessions)[UsageGroup.CLAUDE_MAIN].thinking_reread, 400)  # r2 and r3
        self.assertEqual([band_label(n) for n in (99_999, 100_000, 900_000)], ["under 100K", "100-200K", "over 700K"])
        self.assertIn(MISS_IDLE_OVER_LIFETIME, report_context_growth.render(ReportContext(claude_projects=self.root)))


class StopHooksTest(TranscriptCase):
    def test_blocked_stop_is_charged_the_requests_made_before_the_next_prompt(self):
        hooks = [{"command": "/usr/bin/python3 /x/skills/consolidate/stop_hook.py"}]
        self.write("proj/s1.jsonl", [
            prompt("do it"),
            assistant("r1", context=(0, 0, 500_000), output=10),
            system("stop_hook_summary", hookInfos=hooks),
            attachment("hook_blocking_error", rendered="e" * 560),
            assistant("r2", context=(0, 300, 500_010), output=40),
            assistant("r3", context=(0, 100, 500_350), output=20),
            prompt("thanks"),
            assistant("r4", context=(0, 50, 500_470), output=5),
        ])
        sessions = self.load()
        self.assertEqual(dict(stop_hook_runs(sessions)), {"stops": 1, "stop_hook.py": 1})
        (block,) = stop_hook_blocks(sessions)
        self.assertEqual((block.feedback_chars, block.extra_requests, block.output), (560, 2, 60))
        self.assertEqual(block.input_side, 500_310 + 500_450)
        self.assertIn("Blocked stops: 1", report_stop_hooks.render(ReportContext(claude_projects=self.root)))


class HandoffsTest(TranscriptCase):
    def test_reads_shell_commands_and_writes_of_handoff_notes_are_counted(self):
        note = "/repo/.agent/handoffs/migration.md"
        self.write("proj/s1.jsonl", [
            prompt("resume the migration"),
            assistant("r1", tools=[
                tool_use("t1", "Bash", command="ls /repo/.agent/handoffs/"),
                tool_use("t2", "Read", file_path=note),
                tool_use("t3", "Read", file_path="/repo/README.md"),
            ]),
            tool_result("t1", "m" * 20), tool_result("t2", "n" * 2_400), tool_result("t3", "r" * 999),
            assistant("r2", tools=[tool_use("t4", "Write", file_path=note, content="w" * 1_500)]),
        ])
        activity = handoff_activity(self.load())[UsageGroup.CLAUDE_MAIN]
        self.assertEqual((activity.reads, activity.read_chars), (1, 2_400))
        self.assertEqual((activity.shell_commands, activity.shell_chars), (1, 20))
        self.assertEqual((activity.writes, activity.written_chars), (1, 1_500))
        self.assertAlmostEqual(activity.reread_tokens, 2_420 / 2.4)
        context = ReportContext(claude_projects=self.root, repos_root=self.root)
        self.assertIn("Notes on disk: 0 files", report_handoffs.render(context))


class TextReportTest(TranscriptCase):
    def test_token_counts_are_abbreviated_and_tables_aligned(self):
        self.assertEqual([tokens(n) for n in (950, 359_000, 12_300_000, 1_439_000_000)],
                         ["950", "359K", "12.3M", "1.44B"])
        self.assertEqual(table(["name", "n"], [["a", 5], ["long", 12]]).splitlines(),
                         ["name   n", "----  --", "a      5", "long  12"])
