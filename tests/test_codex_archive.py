"""The codex report covers active and archived rollouts together and counts each rollout once."""
import contextlib
import glob
import io
import json
import os
import subprocess
import sys
from pathlib import Path
from unittest import mock

from tests.test_counted_events import AFTER, BEFORE, FIRST, LAST, RANGE, CodexRolloutCase
from tests.test_report_codex import token_count
from usage_analytics.cli import main
from usage_analytics.reports.codex import read_sessions, render
from usage_analytics.reports.codex_forks import read_rollouts
from usage_analytics.reports.context import ReportContext
from usage_analytics.request_turns import DateWindow

ACTIVE = "sessions/2026/10/01/"
ARCHIVED = "archived_sessions/"


class CodexArchiveTest(CodexRolloutCase):
    directories = (ACTIVE, ARCHIVED)

    def setUp(self) -> None:
        super().setUp()
        for directory in (ACTIVE, ARCHIVED):
            os.makedirs(os.path.join(self.root, directory))

    def codex_roots(self):
        return [os.path.join(self.root, directory.split("/")[0]) for directory in self.directories]

    def in_any_order(self, *options) -> str:
        """The report, after checking that the order of the two directories does not change it."""
        text = self.report("codex", *options)
        self.directories = self.directories[::-1]
        self.assertEqual(self.report("codex", *options), text)
        return text

    def assert_usage(self, options, sessions, total, cached, output) -> None:
        self.assertIn(f"Sessions with usage: {sessions}\nInput: {total}, from cache: {cached}\nOutput: {output},",
                      self.in_any_order(*options))

    def clear(self) -> None:
        for directory in (ACTIVE, ARCHIVED):
            for name in os.listdir(os.path.join(self.root, directory)):
                os.remove(os.path.join(self.root, directory, name))

    def parent(self):
        return [token_count(BEFORE, 400, 400, 300, 40, 10), token_count(BEFORE, 600, 1_000, 800, 100, 20)]

    def child(self):
        """Opens at the parent's 1,000 input with its own 200 on top, then adds 300."""
        opening = token_count(FIRST, 200, 1_200, 900, 120, 30)
        opening["payload"]["info"]["last_token_usage"].update(
            cached_input_tokens=100, output_tokens=20, reasoning_output_tokens=10)
        return [opening, token_count(AFTER, 300, 1_500, 1_000, 150, 40)]

    def test_archived_session_counts_in_every_table(self):
        self.write_rollout([token_count(FIRST, 100, 100, 50, 10, 35)], name=ARCHIVED + "a.jsonl", id="a")
        text = self.in_any_order()
        self.assertIn("Sessions with usage: 1\nInput: 100, from cache: 50.0%\nOutput: 10,", text)
        self.assertEqual(self.row(text, "2026-09-28"), ["1", "100", "50.0%", "10"])
        self.assertEqual(self.row(text, "2026-10"), ["100"])
        self.assertEqual(self.row(text, "2026-10-01"), ["35%"])

    def test_both_directories_are_read_by_default(self):
        home = os.path.join(self.root, "home")
        for directory, size in ((ACTIVE, 100), (ARCHIVED, 20)):
            path = os.path.join(home, ".codex", directory)
            os.makedirs(path)
            with open(os.path.join(path, "a.jsonl"), "w") as handle:
                handle.write(json.dumps(token_count(FIRST, size, size, 0, 1, 10)) + "\n")
        result = subprocess.run([sys.executable, "-m", "usage_analytics", "codex"],
                                capture_output=True, text=True, env={**os.environ, "HOME": home}, check=False)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("Sessions with usage: 2\nInput: 120,", result.stdout)

    def test_rollout_in_both_directories_is_counted_once(self):
        whole = [*self.parent(), token_count(FIRST, 200, 1_200, 900, 120, 30)]
        # A copy can be cut short, if the session went on after it was made.
        for active, archived in ((whole, whole), (whole, whole[:2]), (whole[:1], whole)):
            # The copy's file name can differ, and then sort before or after.
            for name in ("a.jsonl", "b.jsonl", "c.jsonl"):
                with self.subTest(active=len(active), archived=len(archived), name=name):
                    self.clear()
                    self.write_rollout(active, name=ACTIVE + "b.jsonl", id="s")
                    self.write_rollout(archived, name=ARCHIVED + name, id="s")
                    self.assert_usage((), 1, "1.20K", "75.0%", 120)

    def test_moving_a_session_to_the_archive_does_not_change_the_report(self):
        reports = set()
        for directory in (ACTIVE, ARCHIVED):
            self.clear()
            self.write_rollout(self.parent(), name=ACTIVE + "a.jsonl", id="parent")
            self.write_rollout(self.child(), name=directory + "b.jsonl", id="child", forked_from_id="parent")
            reports.add(self.in_any_order())
        self.assertEqual(len(reports), 1)

    def test_files_of_one_session_that_are_not_copies_both_count(self):
        base = {"thread_id": "parent", "end_ordinal_exclusive": 40}
        for first, resumed in ((ACTIVE, ARCHIVED), (ARCHIVED, ACTIVE)):
            with self.subTest(first=first):
                self.clear()
                self.write_rollout(self.parent(), name=first + "a.jsonl", id="parent")
                self.write_rollout(self.child(), name=resumed + "b.jsonl", id="parent", history_base=base)
                self.assert_usage((), 2, "1.50K", "66.7%", 150)

    def test_rollouts_without_an_id_are_never_taken_for_copies(self):
        for directory in (ACTIVE, ARCHIVED):
            self.write_rollout([token_count(FIRST, 100, 100, 50, 10, 10)], name=directory + "a.jsonl")
        self.assert_usage((), 2, 200, "50.0%", 20)

    def test_fork_whose_parent_is_in_the_other_directory(self):
        replay = [token_count(FIRST, 400, 400, 300, 40, 10), token_count(LAST, 600, 1_000, 800, 100, 20)]
        for parent, child in ((ARCHIVED, ACTIVE), (ACTIVE, ARCHIVED)):
            for replayed in ([], replay):
                with self.subTest(parent=parent, replayed=len(replayed)):
                    self.clear()
                    self.write_rollout(self.parent(), name=parent + "a.jsonl", id="parent")
                    self.write_rollout([*replayed, *self.child()], name=child + "b.jsonl", id="child",
                                       forked_from_id="parent")
                    self.assert_usage((), 2, "1.50K", "66.7%", 150)

    def test_replay_that_spans_a_resume_across_directories(self):
        base = {"thread_id": "parent", "end_ordinal_exclusive": 40}
        for first, resumed in ((ACTIVE, ARCHIVED), (ARCHIVED, ACTIVE)):
            with self.subTest(first=first):
                self.clear()
                self.write_rollout(self.parent()[:1], name=first + "a.jsonl", id="parent")
                self.write_rollout(self.parent()[1:], name=resumed + "b.jsonl", id="parent", history_base=base)
                self.write_rollout([
                    token_count(FIRST, 400, 400, 300, 40, 10), token_count(LAST, 600, 1_000, 800, 100, 20),
                    token_count(AFTER, 200, 1_200, 900, 120, 30),
                ], name=ACTIVE + "c.jsonl", id="child", forked_from_id="parent")
                text = self.in_any_order()
                self.assertIn("Sessions with usage: 3\nInput: 1.20K,", text)

    def test_ranges_split_over_both_directories_add_up_to_the_whole(self):
        self.write_rollout([token_count(BEFORE, 100, 100, 0, 10, 10), token_count(FIRST, 30, 130, 0, 13, 10),
                            token_count(AFTER, 5, 135, 0, 14, 10)], name=ACTIVE + "a.jsonl", id="a")
        self.write_rollout([token_count(BEFORE, 200, 200, 0, 20, 10), token_count(LAST, 40, 240, 0, 24, 10),
                            token_count(AFTER, 7, 247, 0, 26, 10)], name=ARCHIVED + "b.jsonl", id="b")
        self.assert_usage((), 2, 382, "0.0%", 40)
        self.assert_usage(("--until", "2026-09-30"), 2, 300, "0.0%", 30)
        self.assert_usage(RANGE, 2, 70, "0.0%", 7)
        self.assert_usage(("--since", "2026-10-03"), 2, 12, "0.0%", 3)

    def test_a_directory_given_alone_is_one_root(self):
        active = os.path.join(self.root, "sessions")
        self.write_rollout([token_count(FIRST, 100, 100, 50, 10, 35)], name=ACTIVE + "a.jsonl", id="a")
        search = glob.glob

        def search_inside_the_root(pattern, **options):
            self.assertTrue(pattern.startswith(active), pattern)  # never let a wrong root reach the disk
            return search(pattern, **options)

        with mock.patch("glob.glob", search_inside_the_root):
            listed = read_sessions([active], DateWindow())
            self.assertEqual([session.input for session in listed[0]], [100])
            for root in (active, Path(active), [Path(active)], (active,)):
                with self.subTest(root=root):
                    self.assertEqual(read_sessions(root, DateWindow()), listed)
                    self.assertEqual(len(read_rollouts(root)), 1)
                    self.assertIn("Input: 100,", render(ReportContext(codex_sessions=root)))

    def test_roots_that_name_no_directory_are_refused(self):
        with mock.patch("glob.glob", side_effect=AssertionError("searched")):
            for root in ("", [""], [self.root, ""], []):
                with self.subTest(root=root), self.assertRaises(ValueError):
                    read_sessions(root, DateWindow())
            for root in (None, 7, b"/tmp", [None], [b"/tmp"], [[self.root]]):
                with self.subTest(root=root), self.assertRaises(TypeError):
                    read_sessions(root, DateWindow())
            with contextlib.redirect_stderr(io.StringIO()) as errors, self.assertRaises(SystemExit) as stopped:
                main(["codex", "--codex-sessions", ""])
        self.assertEqual(stopped.exception.code, 2)
        self.assertIn("--codex-sessions", errors.getvalue())

    def test_copy_is_recognised_by_its_times_and_counters_alone(self):
        def other_reading(event):
            event["payload"]["rate_limits"]["primary"]["used_percent"] = 99

        def other_ordinal(event):
            event["ordinal"] = 7

        def other_fields(event):
            event["payload"]["info"]["total_token_usage"]["cache_write_input_tokens"] = 0
            event["payload"]["info"]["model_context_window"] = 1

        for change in (other_reading, other_ordinal, other_fields):
            for whole, short in ((ACTIVE, ARCHIVED), (ARCHIVED, ACTIVE)):
                with self.subTest(change=change.__name__, whole=whole):
                    self.clear()
                    copied = self.parent()[:1]
                    change(copied[0])
                    self.write_rollout(self.parent(), name=whole + "a.jsonl", id="s")
                    self.write_rollout(copied, name=short + "b.jsonl", id="s")
                    self.assert_usage((), 1, "1.00K", "80.0%", 100)

    def test_same_counters_at_another_time_are_not_a_copy(self):
        self.write_rollout([token_count(FIRST, 100, 100, 50, 10, 10)], name=ACTIVE + "a.jsonl", id="s")
        self.write_rollout([token_count(LAST, 100, 100, 50, 10, 10)], name=ARCHIVED + "a.jsonl", id="s")
        self.assert_usage((), 2, 200, "50.0%", 20)

    def test_equal_copies_with_different_readings_give_one_result_in_any_order(self):
        reports = set()
        for readings in ((10, 99), (99, 10)):
            for directory, reading in zip((ACTIVE, ARCHIVED), readings):
                self.write_rollout([token_count(FIRST, 100, 100, 50, 10, reading)], name=directory + "a.jsonl", id="s")
            reports.add(self.in_any_order())
        self.assertEqual(len(reports), 1)
