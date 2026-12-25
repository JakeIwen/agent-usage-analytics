from tests.transcript_fixtures import TranscriptCase, assistant, prompt, tool_result, tool_use
from usage_analytics.context_sources import Source
from usage_analytics.reports.composition import combined, composition
from usage_analytics.reports.context import ReportContext
from usage_analytics.reports.totals import group_totals, largest_main_sessions
from usage_analytics.reports import composition as report_composition, totals as report_totals
from usage_analytics.usage_groups import UsageGroup


class CompositionTest(TranscriptCase):
    def write_session(self) -> None:
        self.write("proj/s1.jsonl", [
            prompt("p" * 240),
            assistant("r1", context=(0, 1_000, 0), output=100, thinking=40,
                      tools=[tool_use("t1", "Read", file_path="/repo/app.py")]),
            tool_result("t1", "f" * 2_400),
            assistant("r2", context=(0, 1_200, 1_000), output=50),
        ])

    def test_input_is_split_by_source_and_summed_over_the_requests_that_reread_it(self):
        self.write_session()
        part = composition(self.load())[UsageGroup.CLAUDE_MAIN]
        self.assertEqual((part.requests, part.input_side), (2, 3_200))
        self.assertAlmostEqual(part.reread[Source.PROMPTS], 200)  # 100 tokens, sent with both requests
        self.assertAlmostEqual(part.reread[Source.FILE_READS], 1_000)  # 1000 tokens, sent once
        self.assertEqual(part.reread[Source.ASSISTANT_OUTPUT], 100)  # r1's output, re-read by r2
        self.assertAlmostEqual(part.remainder, 1_900)
        self.assertEqual(combined([part, part]).input_side, 6_400)

    def test_totals_follow_the_same_requests(self):
        self.write_session()
        sessions = self.load()
        total = group_totals(sessions)[UsageGroup.CLAUDE_MAIN]
        self.assertEqual((total.requests, total.input_side, total.cache_read, total.output, total.thinking),
                         (2, 3_200, 1_000, 150, 40))
        (largest,) = largest_main_sessions(sessions)
        self.assertEqual((largest.requests, largest.peak_context), (2, 2_200))

    def test_reports_render_as_text(self):
        self.write_session()
        context = ReportContext(claude_projects=self.root)
        # source, input tokens, share, added once, re-read
        self.assertRegex(report_composition.render(context), r"user prompts and subagent briefs +200 +6\.2% +100 +2x")
        # group, requests, input, from cache, cache writes, output, thinking, average context
        self.assertRegex(report_totals.render(context),
                         UsageGroup.CLAUDE_MAIN.value + r" +2 +3\.20K +31\.2% +2\.20K +150 +26\.7% +1\.60K")
