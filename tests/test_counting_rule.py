"""Which copy of a repeated event counts, and which UTC day an event falls on."""
import json
import os

from tests.test_report_codex import token_count
from tests.transcript_fixtures import TranscriptCase, assistant, prompt, system, tool_result, tool_use
from usage_analytics.date_buckets import NO_DATE
from usage_analytics.usage_groups import UsageGroup

MAIN = UsageGroup.CLAUDE_MAIN.value
DAY = "2026-10-01"
NOON = "2026-10-01T12:00:00Z"
ON_DAY = ("--since", DAY, "--until", DAY)


def requests(report_row) -> int:
    return int(report_row[0])


class OwnershipTest(TranscriptCase):
    """The original owns a repeated event, whatever the files are called."""

    def in_both_orders(self, original, copy, check) -> None:
        for names in (("a", "b"), ("b", "a")):
            with self.subTest(original=names[0]):
                self.write(f"proj/{names[0]}.jsonl", original)
                self.write(f"proj/{names[1]}.jsonl", copy)
                check()

    @staticmethod
    def load(number, forked=False):
        lines = [
            prompt("go"),
            assistant(f"a{number}", timestamp=NOON,
                      tools=[tool_use(f"t{number}", "Read", file_path=f"/repo{number}/AGENTS.md")]),
            tool_result(f"t{number}", "i" * 100), assistant(f"b{number}", timestamp=NOON),
        ]
        return [{**line, "forkedFrom": {"sessionId": "x"}} for line in lines] if forked else lines

    def transcripts_with_loads(self) -> int:
        (line,) = [line for line in self.report("instructions").splitlines() if line.startswith("Transcripts that")]
        return int(line.split()[-1])

    def test_earliest_timestamp_owns_the_request(self):
        original = [prompt("go"), assistant("r1", timestamp="2026-09-30T12:00:00Z", context=(5, 0, 0))]
        copy = [prompt("go"), assistant("r1", timestamp=NOON, context=(5, 0, 0))]

        def check():
            self.assertNotIn(MAIN, self.report("totals", *ON_DAY))
            self.assertEqual(requests(self.row(self.report("totals", "--until", "2026-09-30"), MAIN)), 1)

        self.in_both_orders(original, copy, check)

    def test_session_that_was_continued_owns_the_shared_lines(self):
        self.in_both_orders(self.load(1), [*self.load(1), *self.load(2)],
                            lambda: self.assertEqual(self.transcripts_with_loads(), 2))

    def test_lines_marked_as_forked_never_own_the_request(self):
        # The original went on for longer than the fork, so its length says nothing.
        original = [*self.load(1), prompt("more"), assistant("r8", timestamp=NOON), assistant("r9", timestamp=NOON)]
        self.write("proj/kept.jsonl", self.load(3))

        def check():
            shown = [line for line in self.report("totals").splitlines() if " proj " in line]
            self.assertEqual(len(shown), 2)  # kept and the original; the fork made no request of its own

        self.in_both_orders(original, [*self.load(1, forked=True), prompt("x")], check)


class EventDateTest(TranscriptCase):
    def test_offset_timestamps_are_dated_in_utc(self):
        self.write("proj/s1.jsonl", [
            prompt("go"), assistant("r1", timestamp="2026-10-02T01:30:00+02:00", context=(5, 0, 0)),
            assistant("r2", timestamp="2026-09-30T23:30:00.123456789-0500", context=(6, 0, 0)),
            assistant("r3", timestamp="2026-10-01T23:30:00-05:00", context=(100, 0, 0)),
            system("stop_hook_summary", uuid="u1", timestamp="2026-10-01T23:30:00-05:00"),
        ])
        text = self.report("totals", *ON_DAY)
        self.assertEqual(self.row(text, MAIN)[:2], ["2", "11"])
        self.assertEqual(self.row(text, "s1 proj")[0], "2026-10-01..2026-10-01")
        self.assertIn("Stops with hooks: 0\n", self.report("stop-hooks", *ON_DAY))
        self.assertIn("Stops with hooks: 1\n", self.report("stop-hooks", "--since", "2026-10-02"))

    def test_undated_events_count_only_without_a_range(self):
        for timestamp in ("", "not a time", 1_790_000_000, ["2026-10-01"]):
            with self.subTest(timestamp=timestamp):
                self.write("proj/s1.jsonl", [
                    prompt("go"), assistant("r1", timestamp=timestamp, context=(0, 50_000, 0)),
                    assistant("r2", timestamp=timestamp, context=(0, 50_000, 0)),
                    system("stop_hook_summary", uuid="u1", timestamp=timestamp),
                ])
                text = self.report("totals")
                self.assertEqual(requests(self.row(text, MAIN)), 2)
                self.assertEqual(self.row(text.split("week starting")[1], NO_DATE), ["100K"])
                self.assertIn("idle time unknown", self.report("growth"))
                self.assertIn("Stops with hooks: 1\n", self.report("stop-hooks"))
                for option in ("--since", "--until"):
                    self.assertNotIn(MAIN, self.report("totals", option, DAY))
                    self.assertIn("Stops with hooks: 0\n", self.report("stop-hooks", option, DAY))

    def test_codex_usage_is_dated_in_utc_and_undated_usage_counts_only_without_a_range(self):
        for timestamp, options, sessions in (
            ("", (), 1), (1_790_000_000, (), 1), (1_790_000_000, ON_DAY, 0), ("", ("--since", DAY), 0), ("", ("--until", DAY), 0),
            ("2026-10-02T01:30:00+02:00", ON_DAY, 1), ("2026-10-01T23:30:00-05:00", ON_DAY, 0),
        ):
            with self.subTest(timestamp=timestamp, options=options):
                with open(os.path.join(self.root, "rollout.jsonl"), "w") as handle:
                    handle.write(json.dumps(token_count(timestamp, 100, 100, 0, 10, 10)))
                self.assertIn(f"Sessions with usage: {sessions}\n", self.report("codex", *options))


class MissingIdTest(TranscriptCase):
    def test_events_without_an_id_are_never_merged(self):
        stop = system("stop_hook_summary", timestamp=NOON)
        lines = [prompt("go"), assistant("", timestamp=NOON), assistant("", timestamp=NOON),
                 prompt("go"), assistant("r1", timestamp=NOON), assistant("", timestamp=NOON), stop, stop]
        self.write("proj/s1.jsonl", lines)
        self.write("proj/s2.jsonl", [prompt("go"), assistant("", timestamp=NOON), stop])
        self.assertEqual(requests(self.row(self.report("totals"), MAIN)), 5)
        self.assertIn("Stops with hooks: 3\n", self.report("stop-hooks"))
