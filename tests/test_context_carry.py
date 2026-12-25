from tests.transcript_fixtures import TranscriptCase, assistant, prompt, system
from usage_analytics.context_carry import CarryIndex
from usage_analytics.request_turns import DateWindow
from usage_analytics.token_rates import CLAUDE_5_CHARS_PER_TOKEN


class ContextCarryTest(TranscriptCase):
    def write_three_requests(self) -> None:
        self.write("proj/s1.jsonl", [
            prompt("one"), assistant("r1", timestamp="2026-10-01T00:00:00Z"),
            prompt("two"), assistant("r2", timestamp="2026-10-02T00:00:00Z"),
            system("compact_boundary"),
            prompt("three"), assistant("r3", timestamp="2026-10-03T00:00:00Z"),
        ])

    def test_content_is_reread_by_each_later_request_until_compaction(self):
        self.write_three_requests()
        (session,) = self.load()
        carry = CarryIndex(session)
        self.assertEqual(carry.item_requests(0), 2)  # r1 and r2; compaction drops it before r3
        self.assertEqual(carry.item_requests(2), 1)
        self.assertEqual(carry.output_requests(0), 1)  # r1's output is re-read by r2 only
        self.assertEqual(carry.output_requests(1), 0)
        self.assertAlmostEqual(carry.item_tokens(0, 240), 2 * 240 / CLAUDE_5_CHARS_PER_TOKEN)

    def test_requests_that_are_not_counted_are_not_counted_as_rereads(self):
        self.write_three_requests()
        (session,) = self.load(DateWindow(since="2026-10-02"))
        carry = CarryIndex(session)
        self.assertEqual(carry.item_requests(0), 1)
        # Reports charge content through item_tokens, which keeps its own running total.
        self.assertAlmostEqual(carry.item_tokens(0, 240), 240 / CLAUDE_5_CHARS_PER_TOKEN)
