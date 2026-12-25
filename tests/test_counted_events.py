"""Every report figure covers the UTC date range and counts a resumed session's copied lines once."""
import itertools
import json
import os
import sqlite3

from tests.test_report_codex import token_count
from tests.transcript_fixtures import TranscriptCase, assistant, attachment, prompt, system, tool_result, tool_use
from usage_analytics.context_sources import Source
from usage_analytics.reports.instructions import CHANNEL_READ, CHANNEL_START
from usage_analytics.usage_groups import UsageGroup

# The range below is inclusive at both ends, so these are the seconds on either side of each bound.
BEFORE = "2026-09-30T23:59:59Z"
FIRST = "2026-10-01T00:00:00Z"
LAST = "2026-10-02T23:59:59Z"
AFTER = "2026-10-03T00:00:00Z"
LATER = "2026-10-03T00:00:05Z"
RANGE = ("--since", "2026-10-01", "--until", "2026-10-02")
MAIN = UsageGroup.CLAUDE_MAIN.value
NOTE = "/repo/.agent/handoffs/note.md"


class CountedEventsCase(TranscriptCase):
    def write_resumed(self, original, continuation) -> None:
        """A session, and a second file holding a copy of its lines followed by new ones."""
        self.write("proj/s1.jsonl", original)
        self.write("proj/s2.jsonl", [*original, *continuation])


class CompositionCountingTest(CountedEventsCase):
    def write_four_days(self) -> None:
        self.write("proj/s1.jsonl", [
            prompt("a" * 240), assistant("r1", timestamp=BEFORE, output=70,
                                         tools=[tool_use("t1", "Read", file_path="/repo/app.py")]),
            tool_result("t1", "f" * 2_400), assistant("r2", timestamp=FIRST, output=30),
            prompt("b" * 720), assistant("r3", timestamp=LAST, output=20),
            prompt("c" * 24_000), assistant("r4", timestamp=AFTER, output=9_000),
        ])

    def test_added_once_holds_only_content_added_in_the_range(self):
        self.write_four_days()
        text = self.report("composition", *RANGE)
        # input tokens, share, added once, re-read. Prompts: 100 tokens from before the range sent
        # twice in it, 300 added in it and sent once.
        self.assertEqual(self.row(text.split(MAIN)[0], Source.PROMPTS.value), ["500", "n/a", "300", "1x"])
        self.assertEqual(self.row(text.split(MAIN)[0], Source.FILE_READS.value), ["2.00K", "n/a", "1.00K", "2x"])
        # r1's 70 tokens are re-read by r2 and r3, r2's 30 by r3.
        self.assertEqual(self.row(text.split(MAIN)[0], Source.ASSISTANT_OUTPUT.value)[::2], ["170", "50"])

    def test_content_from_before_the_range_is_a_reread_not_an_addition(self):
        self.write_four_days()
        text = self.report("composition", "--since", "2026-10-02", "--until", "2026-10-02")
        self.assertEqual(self.row(text.split(MAIN)[0], Source.FILE_READS.value), ["1.00K", "n/a", "0", "1x"])

    def test_resumed_copy_adds_only_its_new_content(self):
        self.write_resumed([prompt("a" * 240), assistant("r1", output=50)],
                           [prompt("b" * 240), assistant("r2")])
        text = self.report("composition")
        # The first prompt is sent with r1 and r2, the second with r2: 300 tokens from 200 added.
        self.assertEqual(self.row(text.split(MAIN)[0], Source.PROMPTS.value), ["300", "n/a", "200", "2x"])
        self.assertEqual(self.row(text.split(MAIN)[0], Source.ASSISTANT_OUTPUT.value)[2], "50")


class StopHookCountingTest(CountedEventsCase):
    @staticmethod
    def stop(uuid, timestamp=FIRST):
        return system("stop_hook_summary", hookInfos=[{"command": "python3 /x/check.py"}],
                      uuid=uuid, timestamp=timestamp)

    @staticmethod
    def block(chars):
        return attachment("hook_blocking_error", rendered="e" * chars)

    def test_runs_are_dated_by_when_the_hook_ran(self):
        self.write("proj/s1.jsonl", [
            prompt("go"), assistant("r1", timestamp=BEFORE), self.stop("u1", BEFORE), self.stop("u2", FIRST),
            prompt("go"), assistant("r2", timestamp=LAST), self.stop("u3", LAST), self.stop("u4", AFTER),
        ])
        text = self.report("stop-hooks", *RANGE)
        self.assertIn("Stops with hooks: 2\n", text)
        self.assertEqual(self.row(text, "check.py"), ["2"])
        self.assertIn("Stops with hooks: 4\n", self.report("stop-hooks"))

    def test_runs_copied_by_a_resume_are_counted_once(self):
        self.write_resumed([prompt("go"), assistant("r1"), self.stop("u1")],
                           [prompt("more"), assistant("r2"), self.stop("u2")])
        text = self.report("stop-hooks")
        self.assertIn("Stops with hooks: 2\n", text)
        self.assertEqual(self.row(text, "check.py"), ["2"])

    def test_runs_without_an_id_or_a_request_still_count(self):
        self.write("proj/s1.jsonl", [self.stop(""), self.stop("", AFTER)])
        self.assertIn("Stops with hooks: 2\n", self.report("stop-hooks"))
        self.assertIn("Stops with hooks: 1\n", self.report("stop-hooks", *RANGE))

    def test_blocks_outside_the_range_are_left_out(self):
        self.write("proj/s1.jsonl", [
            prompt("go"), assistant("r1", timestamp=BEFORE),
            self.block(111), assistant("r2", timestamp=BEFORE, context=(7, 0, 0)),
            prompt("go"), assistant("r3", timestamp=FIRST),
            self.block(222), assistant("r4", timestamp=LAST, context=(40, 0, 0), output=3),
            assistant("r5", timestamp=AFTER, context=(900, 0, 0)),
            prompt("go"), assistant("r6", timestamp=AFTER), self.block(333), assistant("r7", timestamp=AFTER),
        ])
        text = self.report("stop-hooks", *RANGE)
        self.assertIn("Blocked stops: 1, causing 1 extra requests and 40 input tokens", text)
        self.assertEqual(self.row(text, "2026-10-02T23:59"), ["proj", "222", "1", "40", "3"])
        self.assertNotIn("111", text)
        self.assertNotIn("333", text)

    def test_requests_after_midnight_are_charged_to_a_block_from_the_day_before(self):
        self.write("proj/s1.jsonl", [
            prompt("go"), assistant("r1", timestamp=BEFORE),
            self.block(111), assistant("r2", timestamp=BEFORE, context=(10, 0, 0)),
            assistant("r3", timestamp=FIRST, context=(30, 0, 0)),
        ])
        carried = "Of those, 1 extra requests and 30 input tokens follow 1 stops blocked before this range"
        for options, blocks, extra, charged in (((), 1, 2, 40), (("--until", "2026-09-30"), 1, 1, 10),
                                                (("--since", "2026-10-01"), 0, 1, 30)):
            with self.subTest(options=options):
                text = self.report("stop-hooks", *options)
                self.assertIn(f"Blocked stops: {blocks}, causing {extra} extra requests and {charged} input tokens",
                              text)
                self.assertEqual(self.row(text, "2026-09-30T23:59"), ["proj", "111", str(extra), str(charged), "0"])
                self.assertEqual(carried in text, blocks == 0)

    def test_block_copied_by_a_fork_is_listed_once_with_the_requests_of_every_copy(self):
        shared = [prompt("go"), assistant("r1"), self.block(111), assistant("r2", context=(10, 0, 0))]
        self.write("proj/s1.jsonl", [*shared, prompt("another way"), assistant("r3")])
        self.write("proj/s2.jsonl", [*shared, assistant("r4", context=(20, 0, 0)), prompt("thanks"), assistant("r5")])
        self.assertIn("Blocked stops: 1, causing 2 extra requests and 30 input tokens", self.report("stop-hooks"))


class HandoffCountingTest(CountedEventsCase):
    @staticmethod
    def use_notes(number, timestamp, chars):
        """One request that reads a note, lists the folder and writes a note, and one that gets the results."""
        return [
            prompt("go"),
            assistant(f"a{number}", timestamp=timestamp, tools=[
                tool_use(f"r{number}", "Read", file_path=NOTE),
                tool_use(f"b{number}", "Bash", command="cat .agent/handoffs/*.md"),
                tool_use(f"w{number}", "Write", file_path=NOTE, content="w" * chars),
            ]),
            tool_result(f"r{number}", "n" * chars), tool_result(f"b{number}", "s" * chars),
            assistant(f"b{number}", timestamp=timestamp),
        ]

    def test_reads_commands_and_writes_outside_the_range_are_left_out(self):
        self.write("proj/s1.jsonl", [
            *self.use_notes(1, BEFORE, 240), *self.use_notes(2, FIRST, 2_400), *self.use_notes(3, AFTER, 24_000),
        ])
        # reads, chars, shell commands, chars, input tokens, writes, chars. The input tokens keep the
        # first notes' 200 tokens, sent again with both requests in the range.
        self.assertEqual(self.row(self.report("handoffs", *RANGE), MAIN),
                         ["1", "2400", "1", "2400", "2.40K", "1", "2400"])

    def test_notes_only_carried_into_the_range_still_show_their_input(self):
        self.write("proj/s1.jsonl", [*self.use_notes(1, BEFORE, 240), prompt("go"), assistant("r9", timestamp=FIRST)])
        self.assertEqual(self.row(self.report("handoffs", *RANGE), MAIN), ["0", "0", "0", "0", "200", "0", "0"])

    def test_activity_copied_by_a_resume_is_counted_once(self):
        self.write_resumed(self.use_notes(1, FIRST, 240), [prompt("more"), assistant("r9")])
        self.assertEqual(self.row(self.report("handoffs"), MAIN), ["1", "240", "1", "240", "400", "1", "240"])


class SkillCountingTest(CountedEventsCase):
    @staticmethod
    def load_skill(number, timestamp, chars, name="debug"):
        head = f"Base directory for this skill: /x/skills/{name}\n"
        return [
            prompt("go"),
            assistant(f"a{number}", timestamp=timestamp, tools=[tool_use(f"t{number}", "Skill", skill=name)]),
            tool_result(f"t{number}", ""), prompt(head + "d" * (chars - len(head)), meta=True),
            assistant(f"b{number}", timestamp=timestamp),
        ]

    def test_loads_and_calls_outside_the_range_are_left_out(self):
        self.write("proj/s1.jsonl", [
            *self.load_skill(1, BEFORE, 240), *self.load_skill(2, FIRST, 480), *self.load_skill(3, AFTER, 9_600),
            *self.load_skill(4, AFTER, 240, name="late"),
        ])
        text = self.report("skills", *RANGE)
        bodies = text.split("skill body")[1]
        self.assertEqual(self.row(bodies, "debug"), ["1", "480", "400"])  # 100 tokens twice, 200 once
        self.assertNotIn("late", bodies)
        self.assertEqual(self.row(text.split("skill body")[0], "debug"), [MAIN, "1"])

    def test_body_loaded_before_the_range_shows_the_input_it_still_costs(self):
        self.write("proj/s1.jsonl", [*self.load_skill(1, BEFORE, 240), prompt("go"), assistant("r9", timestamp=FIRST)])
        self.assertEqual(self.row(self.report("skills", *RANGE), "debug"), ["0", "240", "100"])

    def test_body_copied_by_a_resume_is_one_load(self):
        self.write_resumed(self.load_skill(1, FIRST, 240), [prompt("more"), assistant("r9")])
        text = self.report("skills")
        self.assertEqual(self.row(text.split("skill body")[1], "debug"), ["1", "240", "200"])
        self.assertEqual(self.row(text.split("skill body")[0], "debug"), [MAIN, "1"])


class InstructionLoadCountingTest(CountedEventsCase):
    @staticmethod
    def read_file(number, timestamp, chars, path="/repo/AGENTS.md"):
        return [
            prompt("go"),
            assistant(f"a{number}", timestamp=timestamp, tools=[tool_use(f"t{number}", "Read", file_path=path)]),
            tool_result(f"t{number}", "i" * chars), assistant(f"b{number}", timestamp=timestamp),
        ]

    def assert_loads(self, text, transcripts, repeated, most, chars) -> None:
        self.assertIn(f"loaded a project instruction file: {transcripts}\n", text)
        self.assertIn(f"more than once: {repeated} (most copies in one transcript: {most})", text)
        self.assertIn(f"second and later copies: {chars}\n", text)

    def test_repeat_in_the_range_of_a_file_first_loaded_before_it_is_a_repeat(self):
        self.write("proj/s1.jsonl", [
            attachment("instructions", files=[{"path": "/repo/AGENTS.md", "content": "a" * 800}], rendered="a" * 800),
            *self.read_file(1, BEFORE, 700), *self.read_file(2, FIRST, 600), *self.read_file(3, AFTER, 500),
        ])
        text = self.report("instructions", *RANGE)
        self.assert_loads(text, transcripts=1, repeated=1, most=3, chars=600)
        self.assertIn(f"  {CHANNEL_READ}: 1\n", text)
        self.assertNotIn(CHANNEL_START + ":", text)
        self.assert_loads(self.report("instructions"), transcripts=1, repeated=1, most=4, chars=700 + 600 + 500)

    def test_repeats_before_or_after_the_range_do_not_make_a_repeat_in_it(self):
        self.write("proj/s1.jsonl", [
            *self.read_file(1, BEFORE, 700), *self.read_file(2, BEFORE, 700),
            *self.read_file(3, FIRST, 600, path="/other/AGENTS.md"),
            *self.read_file(4, AFTER, 500, path="/other/AGENTS.md"),
        ])
        self.write("proj/s2.jsonl", self.read_file(5, BEFORE, 700))
        self.assert_loads(self.report("instructions", *RANGE), transcripts=1, repeated=0, most=1, chars=0)

    def test_daily_repeat_characters_add_up_to_the_whole(self):
        self.write("proj/s1.jsonl", [
            *self.read_file(1, BEFORE, 300), *self.read_file(2, FIRST, 900), *self.read_file(3, LAST, 500),
        ])
        for day, chars in (("2026-09-30", 0), ("2026-10-01", 300), ("2026-10-02", 500)):
            with self.subTest(day=day):
                self.assertIn(f"later copies: {chars}\n",
                              self.report("instructions", "--since", day, "--until", day))
        self.assertIn("later copies: 800\n", self.report("instructions"))

    def test_relative_path_means_the_same_file_in_every_range(self):
        shell = assistant("s1", timestamp=BEFORE, tools=[tool_use("s1", "Bash", command="cat AGENTS.md")])
        self.write("proj/s1.jsonl", [
            *self.read_file(1, BEFORE, 1_000), shell, tool_result("s1", "i" * 500), assistant("s2", timestamp=BEFORE),
            *self.read_file(2, FIRST, 100, path="/other/AGENTS.md"),
            *self.read_file(3, FIRST, 100, path="/other/AGENTS.md"),
            *self.read_file(4, FIRST, 100, path="/other/AGENTS.md"),
        ])
        for options, chars in ((("--until", "2026-09-30"), 500), (("--since", "2026-10-01"), 200), ((), 700)):
            with self.subTest(options=options):
                self.assertIn(f"later copies: {chars}\n", self.report("instructions", *options))

    def test_file_first_read_by_a_relative_path_is_the_next_one_loaded(self):
        self.write("proj/s1.jsonl", [
            prompt("go"), assistant("s1", timestamp=BEFORE, tools=[tool_use("s1", "Bash", command="cat AGENTS.md")]),
            tool_result("s1", "i" * 500), assistant("s2", timestamp=BEFORE), *self.read_file(1, FIRST, 300),
        ])
        for options, chars in ((("--until", "2026-09-30"), 0), (("--since", "2026-10-01"), 300), ((), 300)):
            with self.subTest(options=options):
                self.assertIn(f"later copies: {chars}\n", self.report("instructions", *options))

    def test_resumed_copy_counts_only_when_it_loads_again(self):
        original = self.read_file(1, FIRST, 700)
        self.write_resumed(original, [prompt("more"), assistant("r9")])
        self.assert_loads(self.report("instructions"), transcripts=1, repeated=0, most=1, chars=0)
        self.write_resumed(original, self.read_file(2, FIRST, 600))
        self.assert_loads(self.report("instructions"), transcripts=2, repeated=1, most=2, chars=600)


class CalibrationCountingTest(CountedEventsCase):
    @staticmethod
    def pairs(count, timestamp, start=0):
        """Requests that each add 4800 characters and 2000 tokens to the one before."""
        return [
            line for n in range(start, start + count)
            for line in (prompt("p" * 4_800), assistant(f"r{n}", timestamp=timestamp,
                                                        context=(0, 2_000, 10_000 + 2_000 * n)))
        ]

    def pairs_shown(self, *options):
        lines = [line for line in self.report("calibration", *options).splitlines() if "all content" in line]
        return [int(line.split()[-2]) for line in lines if line.split()[-1] != "token_rates.py."]

    def test_only_requests_in_the_range_are_measured(self):
        self.write("proj/s1.jsonl", [
            *self.pairs(5, BEFORE), *self.pairs(10, FIRST, start=5), *self.pairs(5, AFTER, start=15),
        ])
        self.assertEqual(self.pairs_shown(), [19])
        self.assertEqual(self.pairs_shown(*RANGE), [10])

    def test_pairs_copied_by_a_resume_are_measured_once(self):
        self.write_resumed(self.pairs(10, FIRST), self.pairs(1, FIRST, start=10))
        self.assertEqual(self.pairs_shown(), [10])


class RequestTotalsCountingTest(CountedEventsCase):
    """Figures taken from requests alone."""

    def test_totals_and_growth_cover_the_range_only(self):
        self.write("proj/s1.jsonl", [
            prompt("go"), assistant("r1", timestamp=BEFORE, context=(0, 50_000, 0), output=100, thinking=100),
            assistant("r2", timestamp=FIRST, context=(0, 60_000, 0), output=10, thinking=5),
            assistant("r3", timestamp=LAST, context=(0, 1_000, 60_000), output=10, thinking=5),
            assistant("r4", timestamp=AFTER, context=(0, 70_000, 0), output=1_000, thinking=1_000),
        ])
        totals = self.report("totals", *RANGE)
        self.assertEqual(self.row(totals, MAIN)[:2], ["2", "121K"])
        self.assertEqual(self.row(totals, "s1 proj")[:3], ["2026-10-01..2026-10-02", "2", "121K"])
        growth = self.report("growth", *RANGE)
        # output, thinking share, thinking re-read (r1's by r2 and r3, r2's by r3), share of input
        self.assertEqual(self.row(growth.split("Thinking stays")[1], MAIN), ["20", "50.0%", "205", "0.2%"])
        # r1 is outside the range but is what r2 failed to read back from cache.
        self.assertEqual(self.row(growth, f"{MAIN}: idle under 5 minutes")[:2], ["1", "60.0K"])

    def test_resumed_copy_adds_only_its_new_requests(self):
        original = [prompt("go"), assistant("r1", context=(0, 50_000, 0), output=10, thinking=10)]
        self.write_resumed(original, [prompt("more"), assistant("r2", context=(0, 10, 50_000), output=10)])
        self.assertEqual(self.row(self.report("totals"), MAIN)[:2], ["2", "100K"])
        self.assertEqual(self.row(self.report("growth").split("Thinking stays")[1], MAIN)[:3], ["20", "50.0%", "10"])


class RtkCountingTest(CountedEventsCase):
    def setUp(self) -> None:
        super().setUp()
        connection = sqlite3.connect(os.path.join(self.root, "history.db"))
        connection.execute("create table commands (timestamp text, original_cmd text, rtk_cmd text, "
                           "input_tokens integer, output_tokens integer, saved_tokens integer)")
        connection.executemany("insert into commands values (?, 'git diff', 'rtk git diff', 100, 10, 90)",
                               [(BEFORE,), (FIRST,), (LAST,), (AFTER,)])
        connection.commit()
        connection.close()

    @staticmethod
    def bash(request_id, command, timestamp=FIRST, filtered=False):
        """A Bash call, rewritten by the RTK hook when `filtered`, and its result."""
        hook = attachment("hook_success", toolUseID=request_id, stdout="RTK auto-rewrite" if filtered else "")
        call = assistant(request_id, timestamp=timestamp, tools=[tool_use(request_id, "Bash", command=command)])
        return [call, hook, tool_result(request_id, "output")]

    def assert_reruns(self, count, *options) -> None:
        self.assertRegex(self.report("rtk", *options), rf"Calls starting with `rtk proxy`: \d+, of which {count} repeat")

    def test_rerun_of_a_command_from_just_before_the_range_is_a_rerun(self):
        self.write("proj/s1.jsonl", [
            prompt("go"), *self.bash("r1", "git diff a", BEFORE, filtered=True),
            *self.bash("r2", "rtk proxy git diff a", FIRST), *self.bash("r3", "rtk proxy git diff a", AFTER),
        ])
        text = self.report("rtk", *RANGE)
        self.assertIn("RTK log: 2 commands, 2026-10-01 to 2026-10-02", text)
        self.assertIn("Bash calls in transcripts: 1,", text)
        self.assertIn("Calls starting with `rtk proxy`: 1, of which 1 repeat", text)

    def test_rerun_right_after_a_resume_is_a_rerun(self):
        self.write_resumed([prompt("go"), *self.bash("r1", "git diff a", filtered=True)],
                           [prompt("again"), *self.bash("r2", "rtk proxy git diff a")])
        text = self.report("rtk")
        self.assertIn("Bash calls in transcripts: 2,", text)
        self.assertIn("Calls starting with `rtk proxy`: 1, of which 1 repeat", text)

    def test_only_a_command_that_went_through_the_filter_can_be_rerun(self):
        proxy = "rtk proxy git diff a"
        for name, first, filtered, reruns in (("proxy", proxy, False, 0), ("not rewritten", "git diff a", False, 0),
                                              ("rewritten", "git diff a", True, 1), ("typed", "rtk git diff a", False, 1)):
            with self.subTest(first=name):
                self.write("proj/s1.jsonl", [
                    prompt("go"), *self.bash("r1", first, BEFORE, filtered), *self.bash("r2", proxy, FIRST),
                ])
                self.assert_reruns(reruns)
                self.assert_reruns(reruns, *RANGE)

    def test_bypasses_still_use_up_the_look_back(self):
        self.write("proj/s1.jsonl", [
            prompt("go"), *self.bash("r0", "git diff a", filtered=True),
            *[line for n in range(1, 8) for line in self.bash(f"r{n}", "rtk proxy git diff a")],
        ])
        self.assert_reruns(6)  # the seventh is too far from the filtered run


class CodexRolloutCase(CountedEventsCase):
    def write_rollout(self, events, name="rollout.jsonl", started=None, **metadata) -> None:
        with open(os.path.join(self.root, name), "w") as handle:
            meta = {"type": "session_meta", "timestamp": events[0]["timestamp"] if started is None else started,
                    "payload": metadata}
            handle.write("".join(json.dumps(line) + "\n" for line in [meta, *events]))

    def assert_usage(self, options, sessions, total, cached, output) -> None:
        text = self.report("codex", *options)
        self.assertIn(f"Sessions with usage: {sessions}\nInput: {total}, from cache: {cached}\nOutput: {output},", text)


class CodexCountingTest(CodexRolloutCase):
    def write_four_days(self) -> None:
        self.write_rollout([
            token_count(BEFORE, 1_000, 1_000, 800, 100, 10), token_count(FIRST, 1_500, 2_500, 2_000, 140, 20),
            token_count(LAST, 2_000, 4_500, 3_500, 200, 30), token_count(AFTER, 9_000, 13_500, 9_000, 900, 40),
        ])

    def test_session_that_crosses_the_range_contributes_its_usage_inside_it(self):
        self.write_four_days()
        text = self.report("codex", *RANGE)
        self.assertIn("Sessions with usage: 1\nInput: 3.50K, from cache: 77.1%\nOutput: 100, of which reasoning 50",
                      text)
        self.assertEqual(self.row(text, "2026-09-28"), ["1", "3.50K", "77.1%", "100"])
        self.assertNotIn("10%", text)
        self.assertNotIn("40%", text)

    def test_first_request_size_belongs_to_the_day_the_session_started(self):
        self.write_four_days()
        self.assertNotIn("2026-10  ", self.report("codex", *RANGE))
        self.assertEqual(self.row(self.report("codex", "--until", "2026-09-30"), "2026-09"), ["1.00K"])

    def test_repeated_counter_in_the_range_is_not_usage(self):
        self.write_rollout([token_count(BEFORE, 1_000, 1_000, 0, 100, 10), token_count(FIRST, 1_000, 1_000, 0, 100, 10)])
        self.assertIn("Sessions with usage: 0\n", self.report("codex", *RANGE))

    def test_fork_that_crosses_the_range_still_skips_the_parents_usage(self):
        self.write_rollout([token_count(BEFORE, 1_000, 1_000, 0, 100, 10)], name="a.jsonl", id="parent")
        self.write_rollout([
            token_count(BEFORE, 1_000, 1_000, 0, 100, 10), token_count(BEFORE, 200, 1_200, 0, 120, 10),
            token_count(FIRST, 300, 1_500, 0, 150, 10),
        ], name="b.jsonl", id="child", forked_from_id="parent")
        self.assertIn("Input: 300,", self.report("codex", *RANGE))
        # The parent's own 1,000 and the 200 the child added that day.
        self.assertIn("Input: 1.20K,", self.report("codex", "--until", "2026-09-30"))

    def test_drop_with_an_incomplete_last_request_never_mixes_in_cumulative_fields(self):
        for last, total, cached, output in (({"input_tokens": 10}, 910, "89.0%", 90),
                                            ({"cached_input_tokens": 5, "reasoning_output_tokens": 3}, 900, "90.0%", 90)):
            with self.subTest(last=last):
                dropped = token_count(FIRST, 10, 700, 600, 70, 10)
                dropped["payload"]["info"]["last_token_usage"] = last
                self.write_rollout([token_count(BEFORE, 900, 900, 810, 90, 10), dropped])
                self.assert_usage((), 1, total, cached, output)

    def test_usage_on_both_sides_of_a_counter_reset_is_counted(self):
        self.write_rollout([
            token_count(FIRST, 600, 600, 300, 60, 10), token_count(FIRST, 200, 800, 400, 80, 10),
            token_count(FIRST, 100, 100, 50, 10, 10), token_count(FIRST, 100, 100, 50, 10, 10),
            token_count(LAST, 50, 150, 75, 15, 10),
        ])
        self.assert_usage((), 1, 950, "50.0%", 95)
        self.assert_usage(("--until", "2026-10-01"), 1, 900, "50.0%", 90)
        self.assert_usage(("--since", "2026-10-02"), 1, 50, "50.0%", 5)

    def test_reset_on_the_first_day_of_the_range_does_not_subtract_the_old_counter(self):
        self.write_rollout([
            token_count(BEFORE, 900, 900, 810, 90, 10),
            token_count(FIRST, 100, 100, 50, 10, 10), token_count(FIRST, 850, 950, 60, 95, 10),
        ])
        self.assert_usage(RANGE, 1, 950, "6.3%", 95)
        self.assert_usage((), 1, "1.85K", "47.0%", 185)

    def test_counter_that_drops_without_restarting_adds_only_its_last_request(self):
        dropped = token_count(FIRST, 10, 700, 600, 70, 10)
        dropped["payload"]["info"]["last_token_usage"].update(
            cached_input_tokens=5, output_tokens=2, reasoning_output_tokens=1)
        self.write_rollout([token_count(BEFORE, 900, 900, 810, 90, 10), dropped,
                            token_count(FIRST, 100, 800, 650, 80, 10)])
        self.assert_usage((), 1, "1.01K", "85.6%", 102)
        self.assert_usage(RANGE, 1, 110, "50.0%", 12)


class CodexInheritedBalanceTest(CodexRolloutCase):
    """A rollout that continues earlier history opens with that history's counter already on its own."""

    BASE = {"thread_id": "parent", "end_ordinal_exclusive": 40, "end_byte_offset": 9_000}
    LINEAGES = {
        "fork that refers to its history": {"id": "child", "forked_from_id": "parent", "history_base": BASE},
        "resumed in a new file": {"id": "parent", "history_base": BASE},
        "fork without a reference": {"id": "child", "forked_from_id": "parent"},
        "spawned from the parent": {
            "id": "child", "source": {"subagent": {"thread_spawn": {"parent_thread_id": "parent"}}}},
    }

    def write_parent(self, name="a.jsonl") -> None:
        self.write_rollout([token_count(BEFORE, 400, 400, 300, 40, 10), token_count(BEFORE, 600, 1_000, 800, 100, 10)],
                           name=name, id="parent")

    def continuation(self):
        """Opens at the parent's 1,000 input and 100 output plus its own first request, then adds another."""
        opening = token_count(FIRST, 200, 1_200, 900, 120, 10)
        opening["payload"]["info"]["last_token_usage"] = {
            "input_tokens": 200, "cached_input_tokens": 100, "output_tokens": 20, "reasoning_output_tokens": 10}
        return [opening, token_count(LAST, 300, 1_500, 1_000, 150, 10)]

    def test_opening_balance_is_counted_only_in_the_session_it_came_from(self):
        for lineage, metadata in self.LINEAGES.items():
            for parent, child in (("a.jsonl", "b.jsonl"), ("b.jsonl", "a.jsonl")):
                with self.subTest(lineage=lineage, child=child):
                    self.write_parent(parent)
                    self.write_rollout(self.continuation(), name=child, **metadata)
                    self.assert_usage((), 2, "1.50K", "66.7%", 150)

    def test_opening_balance_is_not_counted_when_the_session_it_came_from_is_gone(self):
        for lineage, metadata in self.LINEAGES.items():
            with self.subTest(lineage=lineage):
                self.write_rollout(self.continuation(), **metadata)
                self.assert_usage((), 1, 500, "40.0%", 50)

    def test_ranges_split_across_the_fork_add_up_to_the_whole(self):
        self.write_parent()
        self.write_rollout(self.continuation(), name="b.jsonl", **self.LINEAGES["fork that refers to its history"])
        self.assert_usage(("--until", "2026-09-30"), 1, "1.00K", "80.0%", 100)
        self.assert_usage(("--since", "2026-10-01", "--until", "2026-10-01"), 1, 200, "50.0%", 20)
        self.assert_usage(("--since", "2026-10-02"), 1, 300, "33.3%", 30)
        self.assert_usage(("--since", "2026-10-01"), 1, 500, "40.0%", 50)

    def test_replayed_opening_events_are_skipped_and_their_balance_subtracted_once(self):
        self.write_parent()
        replay = [token_count(FIRST, 400, 400, 300, 40, 10), token_count(FIRST, 600, 1_000, 800, 100, 10)]
        self.write_rollout([*replay, *self.continuation()], name="b.jsonl",
                           **self.LINEAGES["fork that refers to its history"])
        self.assert_usage((), 2, "1.50K", "66.7%", 150)

    def test_counter_that_drops_after_an_inherited_opening(self):
        self.write_rollout([*self.continuation(), token_count(LAST, 100, 100, 50, 10, 10),
                            token_count(LAST, 50, 150, 75, 15, 10)],
                           **self.LINEAGES["fork that refers to its history"])
        self.assert_usage((), 1, 650, "42.3%", 65)

    def test_continued_session_whose_counter_started_from_zero_keeps_its_opening(self):
        self.write_rollout([token_count(FIRST, 200, 200, 100, 20, 10), token_count(LAST, 300, 500, 200, 50, 10)],
                           **self.LINEAGES["fork that refers to its history"])
        self.assert_usage((), 1, 500, "40.0%", 50)

    def test_opening_that_does_not_say_what_its_own_request_used(self):
        for last in (None, {}, {"output_tokens": 20}):
            events = self.continuation()
            events[0]["payload"]["info"]["last_token_usage"] = last
            with self.subTest(last=last, continues=True):
                self.write_rollout(events, **self.LINEAGES["fork that refers to its history"])
                self.assert_usage((), 1, 300, "33.3%", 30)
            with self.subTest(last=last, continues=False):
                self.write_rollout(events, id="ordinary")
                self.assert_usage((), 1, "1.50K", "66.7%", 150)

    def test_opening_balance_of_a_session_that_continues_nothing_is_its_own(self):
        for metadata in ({"id": "ordinary"}, {"id": "ordinary", "history_base": None},
                         {"id": "ordinary", "forked_from_id": "ordinary"}):
            with self.subTest(metadata=metadata):
                self.write_rollout(self.continuation(), **metadata)
                self.assert_usage((), 1, "1.50K", "66.7%", 150)

    def test_replay_is_matched_against_the_first_file_of_a_resumed_parent(self):
        for first, resumed in (("a.jsonl", "b.jsonl"), ("b.jsonl", "a.jsonl")):
            with self.subTest(first=first):
                self.write_parent(first)
                self.write_rollout(self.continuation(), name=resumed, **self.LINEAGES["resumed in a new file"])
                self.write_rollout([token_count(AFTER, 400, 400, 300, 40, 10), token_count(LATER, 70, 470, 300, 47, 10)],
                                   name="c.jsonl", id="grandchild", forked_from_id="parent")
                self.assert_usage((), 3, "1.57K", "63.7%", 157)

    def write_resumed_parent(self, original, resumed, started=None) -> None:
        """400 input in the original file up to line 40, where the resumed file goes on with 600."""
        first = [token_count("2026-09-30T10:00:00Z", 400, 400, 300, 40, 10),
                 # Added after the point the session was resumed from, so not part of its history.
                 token_count("2026-09-30T10:01:00Z", 50, 450, 300, 45, 10)]
        self.write_rollout([{**first[0], "ordinal": 39}, {**first[1], "ordinal": 40}],
                           name=original, started=started, id="parent")
        self.write_rollout([{**self.after_resume(BEFORE), "ordinal": 45}],
                           name=resumed, started=started, **self.LINEAGES["resumed in a new file"])

    def after_resume(self, timestamp):
        event = token_count(timestamp, 600, 1_000, 800, 100, 10)
        event["payload"]["info"]["last_token_usage"].update(
            cached_input_tokens=500, output_tokens=60, reasoning_output_tokens=30)
        return event

    def test_replay_that_spans_both_files_of_a_resumed_parent(self):
        for started in (None, "", AFTER):  # the files' own start: known, missing, or the same for both
            for original, resumed in (("a.jsonl", "b.jsonl"), ("b.jsonl", "a.jsonl")):
                with self.subTest(started=started, original=original):
                    self.write_resumed_parent(original, resumed, started)
                    self.write_rollout([
                        token_count("2026-10-03T00:00:00.100Z", 400, 400, 300, 40, 10),
                        self.after_resume("2026-10-03T00:00:00.200Z"),
                        token_count("2026-10-03T00:00:09Z", 200, 1_200, 900, 120, 10),
                    ], name="c.jsonl", started=AFTER, id="grandchild", forked_from_id="parent")
                    # 450 and 600 in the parent's two files, and the child's own 200.
                    self.assert_usage((), 3, "1.25K", "72.0%", 125)

    def test_replay_that_spans_a_resume_dated_only_by_time(self):
        for original, resumed in (("a.jsonl", "b.jsonl"), ("b.jsonl", "a.jsonl")):
            with self.subTest(original=original):
                self.write_rollout([token_count(BEFORE, 400, 400, 300, 40, 10), token_count(AFTER, 50, 450, 300, 45, 10)],
                                   name=original, id="parent")
                self.write_rollout([self.after_resume(FIRST)], name=resumed, **self.LINEAGES["resumed in a new file"])
                self.write_rollout([
                    token_count(AFTER, 400, 400, 300, 40, 10), self.after_resume(AFTER),
                    token_count(LATER, 200, 1_200, 900, 120, 10),
                ], name="c.jsonl", id="grandchild", forked_from_id="parent")
                self.assert_usage((), 3, "1.25K", "72.0%", 125)

    def test_replay_that_spans_a_resume_whose_line_number_is_not_logged(self):
        for base in ({"thread_id": "parent"}, {"thread_id": "parent", "end_ordinal_exclusive": None}):
            for ordinals in ((None, None, None), (38, 41, 45)):
                for original, resumed in (("a.jsonl", "b.jsonl"), ("b.jsonl", "a.jsonl")):
                    with self.subTest(base=base, ordinals=ordinals, original=original):
                        events = [token_count(BEFORE, 400, 400, 300, 40, 10), token_count(AFTER, 50, 450, 300, 45, 10),
                                  self.after_resume(FIRST)]
                        first, abandoned, second = [
                            {**event, "ordinal": ordinal} for event, ordinal in zip(events, ordinals)]
                        self.write_rollout([first, abandoned], name=original, id="parent")
                        self.write_rollout([second], name=resumed, id="parent", history_base=base)
                        self.write_rollout([
                            token_count(AFTER, 400, 400, 300, 40, 10), self.after_resume(AFTER),
                            token_count(LATER, 200, 1_200, 900, 120, 10),
                        ], name="c.jsonl", id="grandchild", forked_from_id="parent")
                        self.assert_usage((), 3, "1.25K", "72.0%", 125)

    def test_parent_resumed_twice_from_one_point_gives_the_same_result_in_any_file_order(self):
        for names in itertools.permutations(("a.jsonl", "b.jsonl", "c.jsonl")):
            with self.subTest(names=names):
                self.write_resumed_parent(names[0], names[1], started="")
                other = token_count(BEFORE, 30, 430, 300, 43, 10)
                other["payload"]["info"]["last_token_usage"].update(output_tokens=3, reasoning_output_tokens=1)
                self.write_rollout([other], name=names[2], started="", **self.LINEAGES["resumed in a new file"])
                self.write_rollout([
                    token_count("2026-10-03T00:00:00.100Z", 400, 400, 300, 40, 10),
                    self.after_resume("2026-10-03T00:00:00.200Z"),
                    token_count("2026-10-03T00:00:09Z", 200, 1_200, 900, 120, 10),
                ], name="d.jsonl", started=AFTER, id="grandchild", forked_from_id="parent")
                self.assert_usage((), 4, "1.28K", "70.3%", 128)

    def write_replaying_fork(self, own_last, replayed_total=True) -> None:
        """Replays the parent's 1,000, then has a counter 500 higher at its own first event."""
        self.write_parent()
        replay = [token_count(FIRST, 400, 400, 300, 40, 10), token_count(FIRST, 600, 1_000, 800, 100, 10)]
        if not replayed_total:
            del replay[-1]["payload"]["info"]["total_token_usage"]
        own = token_count(LAST, 200, 1_500, 1_000, 150, 10)
        own["payload"]["info"]["last_token_usage"] = own_last
        self.write_rollout([*replay, own], name="b.jsonl", **self.LINEAGES["fork that refers to its history"])

    def test_counter_at_the_end_of_a_replay_is_the_starting_point(self):
        for own_last in ({"input_tokens": 200, "cached_input_tokens": 100, "output_tokens": 20}, {}, None):
            with self.subTest(own_last=own_last):
                self.write_replaying_fork(own_last)
                self.assert_usage((), 2, "1.50K", "66.7%", 150)

    def test_replay_that_ends_without_a_counter_leaves_the_starting_point_unknown(self):
        self.write_replaying_fork({"input_tokens": 200, "cached_input_tokens": 100, "output_tokens": 20}, False)
        self.assert_usage((), 2, "1.20K", "75.0%", 120)
        self.write_replaying_fork(None, False)
        self.assert_usage((), 1, "1.00K", "80.0%", 100)

    def test_opening_of_unknown_size_is_still_the_first_request(self):
        events = self.continuation()
        events[0]["payload"]["info"]["last_token_usage"] = None
        self.write_rollout(events, **self.LINEAGES["fork that refers to its history"])
        self.assertNotIn("2026-10  ", self.report("codex"))
        self.write_rollout(self.continuation(), **self.LINEAGES["fork that refers to its history"])
        self.assertEqual(self.row(self.report("codex"), "2026-10"), ["200"])

    def write_fork_with_a_gap(self, second_total) -> None:
        """The parent made requests of 100, 250 and 650; the fork opens with the first and one of 650."""
        self.write_rollout([token_count(BEFORE, 100, 100, 0, 10, 10), token_count(BEFORE, 250, 350, 0, 35, 10),
                            token_count(BEFORE, 650, 1_000, 0, 100, 10)], name="a.jsonl", id="parent")
        replayed = token_count(FIRST, 650, second_total, 0, second_total // 10, 10)
        for usage in ("total_token_usage", "last_token_usage"):  # the fork's Codex is newer and logs one more field
            replayed["payload"]["info"][usage]["cache_write_input_tokens"] = 0
        self.write_rollout([token_count(FIRST, 100, 100, 0, 10, 10), replayed,
                            token_count(LAST, 200, second_total + 200, 0, second_total // 10 + 20, 10)],
                           name="b.jsonl", id="child", forked_from_id="parent")

    def test_replay_that_leaves_out_a_parent_request(self):
        self.write_fork_with_a_gap(second_total=1_000)
        self.assert_usage((), 2, "1.20K", "0.0%", 120)

    def test_own_request_the_size_of_a_later_parent_request_ends_the_replay(self):
        self.write_fork_with_a_gap(second_total=750)
        self.assert_usage((), 2, "1.85K", "0.0%", 185)
