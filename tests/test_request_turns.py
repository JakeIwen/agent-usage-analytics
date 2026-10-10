from tests.transcript_fixtures import ASTRA, TranscriptCase, assistant, attachment, prompt, tool_result, tool_use
from usage_analytics.request_turns import DateWindow, ItemOrigin, latest_working_session
from usage_analytics.usage_groups import UsageGroup, usage_group


class RequestTurnsTest(TranscriptCase):
    def test_lines_of_one_response_become_one_request_with_the_final_usage(self):
        self.write("proj/s1.jsonl", [
            prompt("hi"),
            # The gateway's first line reports all input as uncached and no output yet.
            assistant("r1", model=ASTRA, context=(70_000, 0, 0), output=0),
            assistant("r1", model=ASTRA, context=(4_000, 0, 66_000), output=120,
                      tools=[tool_use("t1", "Bash", command="ls")]),
        ])
        (session,) = self.load()
        (turn,) = session.turns
        self.assertEqual(turn.usage.context, 70_000)
        self.assertEqual(turn.usage.cache_read, 66_000)
        self.assertEqual(turn.usage.output, 120)
        self.assertEqual([tool.command for tool in turn.tools], ["ls"])

    def test_request_copied_into_a_resumed_transcript_is_counted_once(self):
        lines = [prompt("hi"), assistant("r1", context=(0, 1_000, 0), output=10)]
        self.write("proj/s1.jsonl", lines)
        self.write("proj/s2.jsonl", lines + [prompt("more"), assistant("r2", context=(0, 100, 1_010), output=5)])
        first, second = self.load()
        self.assertEqual([turn.counted for turn in first.turns], [True])
        self.assertEqual([turn.counted for turn in second.turns], [False, True])

    def test_requests_outside_the_date_window_are_not_counted(self):
        self.write("proj/s1.jsonl", [
            prompt("old"), assistant("r1", timestamp="2026-09-30T23:00:00Z"),
            prompt("new"), assistant("r2", timestamp="2026-10-02T01:00:00Z"),
        ])
        (session,) = self.load(DateWindow(since="2026-10-01"))
        self.assertEqual([turn.counted for turn in session.turns], [False, True])

    def test_tool_result_joins_the_next_request_with_its_call_and_rtk_flag(self):
        self.write("proj/s1.jsonl", [
            prompt("list files"),
            assistant("r1", tools=[tool_use("t1", "Bash", command="ls -la")]),
            attachment("hook_success", toolUseID="t1", hookEvent="PreToolUse",
                       stdout='{"permissionDecisionReason":"RTK auto-rewrite"}'),
            tool_result("t1", "x" * 500),
            assistant("r2"),
        ])
        (session,) = self.load()
        (item,) = session.turns[1].added
        self.assertEqual(item.origin, ItemOrigin.TOOL_RESULT)
        self.assertEqual(item.chars, 500)
        self.assertEqual(item.tool.command, "ls -la")
        self.assertTrue(item.rtk_rewritten)

    def test_subagent_transcripts_are_grouped_apart_from_main_sessions(self):
        self.write("proj/s1.jsonl", [prompt("hi"), assistant("r1")])
        self.write("proj/s1/subagents/agent-a.jsonl", [prompt("brief"), assistant("r2", model=ASTRA)])
        main, sub = self.load()
        self.assertEqual(usage_group(main.is_subagent, main.turns[0].model), UsageGroup.CLAUDE_MAIN)
        self.assertEqual(usage_group(sub.is_subagent, sub.turns[0].model), UsageGroup.GATEWAY_SUB)

    def test_latest_working_session_skips_one_shot_runs(self):
        work = [line for n in range(5) for line in (prompt("go"), assistant(f"w{n}"))]
        self.write("proj/work.jsonl", work)
        self.write("proj/oneshot.jsonl", [prompt("ok?"), assistant("o1", timestamp="2026-10-05T00:00:00Z")])
        self.assertEqual(latest_working_session(self.load()).transcript.session, "work")
