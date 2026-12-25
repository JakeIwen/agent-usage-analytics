import json
import os

from tests.transcript_fixtures import TranscriptCase
from usage_analytics.reports import codex as report_codex
from usage_analytics.reports.codex import first_request_medians, read_sessions, weekly_totals
from usage_analytics.reports.context import ReportContext
from usage_analytics.request_turns import DateWindow


def token_count(timestamp, last_input, total_input, cached, output, used_percent):
    usage = {"input_tokens": total_input, "cached_input_tokens": cached, "output_tokens": output,
             "reasoning_output_tokens": output // 2}
    payload = {
        "type": "token_count",
        "info": {"total_token_usage": usage, "last_token_usage": {"input_tokens": last_input}},
        "rate_limits": {"primary": {"used_percent": used_percent, "window_minutes": 10080}},
    }
    return {"timestamp": timestamp, "type": "event_msg", "payload": payload}


class CodexReportTest(TranscriptCase):
    def write_rollout(self, name, events, metadata=None, timestamp="") -> None:
        path = os.path.join(self.root, "2026", "10", name)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w") as handle:
            handle.write(json.dumps({"type": "session_meta", "timestamp": timestamp,
                                     "payload": metadata or {"cwd": "/repo"}}) + "\n")
            for event in events:
                handle.write(json.dumps(event) + "\n")

    def test_session_totals_come_from_the_last_cumulative_count(self):
        self.write_rollout("rollout-a.jsonl", [
            token_count("2026-10-05T10:00:00Z", 20_000, 20_000, 0, 100, 40.0),
            token_count("2026-10-05T10:05:00Z", 30_000, 50_000, 45_000, 300, 55.0),
        ])
        self.write_rollout("rollout-b.jsonl", [token_count("2026-10-07T09:00:00Z", 24_000, 24_000, 12_000, 50, 70.0)])
        sessions, limits = read_sessions([self.root], DateWindow())
        first = sessions[0]
        self.assertEqual((first.first_request_input, first.input, first.cached_input, first.output),
                         (20_000, 50_000, 45_000, 300))
        self.assertEqual(limits, {"2026-10-05": 55.0, "2026-10-07": 70.0})
        week = weekly_totals(sessions)["2026-10-05"]
        self.assertEqual((week.sessions, week.input, week.cached_input), (2, 74_000, 57_000))
        self.assertEqual(first_request_medians(sessions), {"2026-10": 22_000})
        self.assertIn("Sessions with usage: 2", report_codex.render(ReportContext(codex_sessions=[self.root])))

    def test_date_window_drops_sessions_and_limit_readings_outside_it(self):
        self.write_rollout("rollout-a.jsonl", [token_count("2026-10-05T10:00:00Z", 1, 1, 0, 1, 40.0)])
        sessions, limits = read_sessions([self.root], DateWindow(since="2026-10-06"))
        self.assertEqual((sessions, limits), ([], {}))

    def test_fork_relationships_subtract_only_replayed_cumulative_usage(self):
        relationships = [
            {"forked_from_id": "parent"},
            {"source": {"subagent": {"thread_spawn": {"parent_thread_id": "parent"}}}},
        ]
        for relationship in relationships:
            with self.subTest(relationship=relationship):
                self.write_rollout("parent.jsonl", [
                    token_count("2026-10-05T10:00:00Z", 1000, 1000, 800, 100, 40),
                    token_count("2026-10-05T10:02:00Z", 500, 1500, 1200, 150, 50),
                ], {"id": "parent"})
                self.write_rollout("child.jsonl", [
                    token_count("2026-10-05T10:01:00Z", 1000, 1000, 800, 100, 40),
                    token_count("2026-10-05T10:03:00Z", 200, 1200, 900, 120, 60),
                ], {"id": "child", **relationship}, "2026-10-05T10:01:00Z")
                sessions, limits = read_sessions([self.root], DateWindow())
                self.assertEqual(sum(session.input for session in sessions), 1700)
                child = sessions[0]
                self.assertEqual((child.input, child.cached_input, child.output, child.reasoning,
                                  child.first_request_input), (200, 100, 20, 10, 200))
                self.assertEqual(limits, {"2026-10-05": 60})
                report = report_codex.render(ReportContext(codex_sessions=[self.root]))
                self.assertIn("Input: 1.70K", report)

    def test_parent_usage_after_fork_cannot_mask_identical_child_usage(self):
        self.write_rollout("parent.jsonl", [
            token_count("2026-10-05T10:00:00Z", 1000, 1000, 0, 100, 40),
            token_count("2026-10-05T10:02:00Z", 500, 1500, 0, 150, 50),
        ], {"id": "parent"})
        self.write_rollout("child.jsonl", [
            token_count("2026-10-05T10:01:00Z", 1000, 1000, 0, 100, 40),
            token_count("2026-10-05T10:03:00Z", 500, 1500, 0, 150, 60),
        ], {"id": "child", "forked_from_id": "parent"}, "2026-10-05T10:01:00Z")
        sessions, _ = read_sessions([self.root], DateWindow())
        self.assertEqual([session.input for session in sessions], [500, 1500])
        self.assertEqual(sessions[0].first_request_input, 500)

    def test_child_date_uses_own_usage_and_parent_outside_window_still_anchors_replay(self):
        replay = token_count("2026-10-05T10:00:00Z", 1000, 1000, 0, 100, 80)
        self.write_rollout("parent.jsonl", [replay], {"id": "parent"})
        self.write_rollout("child.jsonl", [
            replay,
            token_count("2026-10-06T10:00:00Z", 200, 1200, 0, 120, 60),
        ], {"id": "child", "forked_from_id": "parent"}, "2026-10-05T11:00:00Z")
        sessions, limits = read_sessions([self.root], DateWindow(since="2026-10-06", until="2026-10-06"))
        self.assertEqual([(s.day, s.input, s.first_request_input) for s in sessions],
                         [("2026-10-06", 200, 200)])
        self.assertEqual(limits, {"2026-10-06": 60})
        self.assertEqual(weekly_totals(sessions)["2026-10-05"].input, 200)
        self.assertEqual(first_request_medians(sessions), {"2026-10": 200})

    def test_missing_parent_skips_dense_rewritten_burst_including_duplicates(self):
        self.write_rollout("child.jsonl", [
            token_count("2026-10-05T10:00:00.900Z", 400, 400, 200, 40, 80),
            token_count("2026-10-05T10:00:01.100Z", 400, 400, 200, 40, 80),
            token_count("2026-10-05T10:00:01.200Z", 600, 1000, 800, 100, 80),
            token_count("2026-10-05T10:00:10Z", 200, 1200, 900, 120, 60),
        ], {"id": "child", "forked_from_id": "missing"}, "2026-10-05T10:00:00.899Z")
        sessions, limits = read_sessions([self.root], DateWindow())
        self.assertEqual([(s.input, s.first_request_input, s.output) for s in sessions], [(200, 200, 20)])
        self.assertEqual(limits, {"2026-10-05": 60})

    def test_missing_parent_without_dense_burst_keeps_usage(self):
        self.write_rollout("child.jsonl", [
            token_count("2026-10-05T10:00:00Z", 1000, 1000, 0, 100, 40),
            token_count("2026-10-05T10:00:10Z", 200, 1200, 0, 120, 60),
        ], {"id": "child", "forked_from_id": "missing"})
        sessions, _ = read_sessions([self.root], DateWindow())
        self.assertEqual([(s.input, s.first_request_input) for s in sessions], [(1200, 1000)])

    def test_self_reference_does_not_remove_dense_usage(self):
        self.write_rollout("self.jsonl", [
            token_count("2026-10-05T10:00:00.100Z", 1000, 1000, 0, 100, 40),
            token_count("2026-10-05T10:00:00.200Z", 200, 1200, 0, 120, 60),
        ], {"id": "self", "forked_from_id": "self"})
        sessions, _ = read_sessions([self.root], DateWindow())
        self.assertEqual(sessions[0].input, 1200)

    def test_non_spawn_sources_and_top_level_parent_field_are_not_fork_evidence(self):
        for source in ("cli", {"subagent": "review"}, {"subagent": {"thread_spawn": "other"}}):
            with self.subTest(source=source):
                self.write_rollout("ordinary.jsonl", [
                    token_count("2026-10-05T10:00:00.100Z", 1000, 1000, 0, 100, 40),
                    token_count("2026-10-05T10:00:00.200Z", 200, 1200, 0, 120, 60),
                ], {"id": "ordinary", "source": source, "parent_thread_id": "not-a-real-fork-field"})
                sessions, _ = read_sessions([self.root], DateWindow())
                self.assertEqual((sessions[0].input, sessions[0].first_request_input), (1200, 1000))

    def test_all_replayed_usage_has_no_own_session_and_skips_replayed_limit_readings(self):
        parent = token_count("2026-10-05T10:00:00Z", 1000, 1000, 0, 100, 40)
        self.write_rollout("parent.jsonl", [parent], {"id": "parent"})
        self.write_rollout("child.jsonl", [
            token_count("2026-10-06T10:00:00Z", 1000, 1000, 0, 100, 95),
            token_count("2026-10-06T10:00:01Z", 1000, 1000, 0, 100, 90),
        ], {"id": "child", "forked_from_id": "parent"}, "2026-10-06T10:00:00Z")
        sessions, limits = read_sessions([self.root], DateWindow())
        self.assertEqual([s.input for s in sessions], [1000])
        self.assertEqual(limits, {"2026-10-05": 40, "2026-10-06": 90})

    def test_matching_stops_at_first_mismatch_even_if_later_requests_match(self):
        self.write_rollout("parent.jsonl", [
            token_count("2026-10-05T09:00:00Z", 400, 400, 0, 40, 40),
            token_count("2026-10-05T09:01:00Z", 600, 1000, 0, 100, 40),
        ], {"id": "parent"})
        self.write_rollout("child.jsonl", [
            token_count("2026-10-05T10:00:00.100Z", 400, 400, 0, 40, 40),
            token_count("2026-10-05T10:00:00.200Z", 200, 600, 0, 60, 40),
            token_count("2026-10-05T10:00:00.300Z", 600, 1200, 0, 120, 60),
        ], {"id": "child", "forked_from_id": "parent"}, "2026-10-05T10:00:00Z")
        sessions, _ = read_sessions([self.root], DateWindow())
        self.assertEqual((sessions[0].input, sessions[0].first_request_input), (800, 200))

    def test_fallback_anchors_partial_parent_history_and_retains_raw_nested_prefix(self):
        self.write_rollout("parent.jsonl", [
            token_count("2026-10-05T09:00:00Z", 100, 100, 0, 10, 40),
            token_count("2026-10-05T09:01:00Z", 400, 500, 0, 50, 40),
        ], {"id": "parent"})
        self.write_rollout("child.jsonl", [
            token_count("2026-10-05T10:00:00.100Z", 400, 500, 0, 50, 40),
            token_count("2026-10-05T10:00:00.200Z", 200, 700, 0, 70, 40),
            token_count("2026-10-05T10:00:10Z", 300, 1000, 0, 100, 60),
        ], {"id": "child", "forked_from_id": "parent"}, "2026-10-05T10:00:00Z")
        self.write_rollout("grandchild.jsonl", [
            token_count("2026-10-05T11:00:00.100Z", 400, 500, 0, 50, 40),
            token_count("2026-10-05T11:00:00.200Z", 200, 700, 0, 70, 40),
            token_count("2026-10-05T11:00:00.300Z", 300, 1000, 0, 100, 60),
            token_count("2026-10-05T11:00:10Z", 50, 1050, 0, 105, 60),
        ], {"id": "grandchild", "forked_from_id": "child"}, "2026-10-05T11:00:00Z")
        sessions, _ = read_sessions([self.root], DateWindow())
        self.assertEqual([s.input for s in sessions], [300, 50, 500])
