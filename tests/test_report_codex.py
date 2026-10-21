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
    def write_rollout(self, name, events) -> None:
        path = os.path.join(self.root, "2026", "10", name)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w") as handle:
            handle.write(json.dumps({"type": "session_meta", "payload": {"cwd": "/repo"}}) + "\n")
            for event in events:
                handle.write(json.dumps(event) + "\n")

    def test_session_totals_come_from_the_last_cumulative_count(self):
        self.write_rollout("rollout-a.jsonl", [
            token_count("2026-10-05T10:00:00Z", 20_000, 20_000, 0, 100, 40.0),
            token_count("2026-10-05T10:05:00Z", 30_000, 50_000, 45_000, 300, 55.0),
        ])
        self.write_rollout("rollout-b.jsonl", [token_count("2026-10-07T09:00:00Z", 24_000, 24_000, 12_000, 50, 70.0)])
        sessions, limits = read_sessions(self.root, DateWindow())
        first = sessions[0]
        self.assertEqual((first.first_request_input, first.input, first.cached_input, first.output),
                         (20_000, 50_000, 45_000, 300))
        self.assertEqual(limits, {"2026-10-05": 55.0, "2026-10-07": 70.0})
        week = weekly_totals(sessions)["2026-10-05"]
        self.assertEqual((week.sessions, week.input, week.cached_input), (2, 74_000, 57_000))
        self.assertEqual(first_request_medians(sessions), {"2026-10": 22_000})
        self.assertIn("Sessions with usage: 2", report_codex.render(ReportContext(codex_sessions=self.root)))

    def test_date_window_drops_sessions_and_limit_readings_outside_it(self):
        self.write_rollout("rollout-a.jsonl", [token_count("2026-10-05T10:00:00Z", 1, 1, 0, 1, 40.0)])
        sessions, limits = read_sessions(self.root, DateWindow(since="2026-10-06"))
        self.assertEqual((sessions, limits), ([], {}))
