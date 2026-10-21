import os

from tests.transcript_fixtures import ASTRA, TranscriptCase, assistant, attachment, prompt, tool_result, tool_use
from usage_analytics.reports import instructions as report_instructions, skills as report_skills
from usage_analytics.reports.context import ReportContext
from usage_analytics.reports.instructions import (
    CHANNEL_INJECTED,
    CHANNEL_SHELL,
    CHANNEL_START,
    claude_md_sections,
    repeated_loads,
)
from usage_analytics.reports.skills import NO_PLUGIN, listing_entries, plugin_of, skill_bodies, skill_calls
from usage_analytics.request_turns import MIN_WORKING_REQUESTS
from usage_analytics.usage_groups import UsageGroup

LISTING = "Skills:\n\n- review: Review a diff.\n- engineering:debug: Structured debugging.\n  More detail."


class InstructionsReportTest(TranscriptCase):
    def test_worktree_copy_and_shell_read_count_as_repeat_loads_of_the_same_file(self):
        self.write("proj/s1.jsonl", [
            attachment("instructions", rendered="x" * 900,
                       files=[{"path": "/repo/AGENTS.md", "content": "a" * 800}]),
            prompt("go"),
            assistant("r1", tools=[tool_use("t1", "Bash", command="cd /repo && cat AGENTS.md | head -50")]),
            attachment("hook_additional_context", rendered="b" * 700,
                       content=["Contents of /repo/.claude/worktrees/a1/AGENTS.md:\n\n# Repo"]),
            tool_result("t1", "c" * 600),
            assistant("r2"),
        ])
        self.write("proj/s2.jsonl", [
            attachment("instructions", rendered="x" * 900,
                       files=[{"path": "/other/AGENTS.md", "content": "a" * 800}]),
            prompt("go"), assistant("r3"),
        ])
        loads = repeated_loads(self.load())
        self.assertEqual((loads.transcripts, loads.repeated, loads.most_copies), (2, 1, 3))
        self.assertEqual(loads.repeat_chars, 700 + 600)
        self.assertEqual(dict(loads.by_channel), {CHANNEL_START: 2, CHANNEL_INJECTED: 1, CHANNEL_SHELL: 1})

    def test_markdown_sections_are_sized_by_heading(self):
        path = os.path.join(self.root, "CLAUDE.md")
        with open(path, "w") as handle:
            handle.write("@RTK.md\n\n## Conventions\n\n- one\n\n## Code shape\n\n- two\n- three\n")
        sections = claude_md_sections(path)
        self.assertEqual([name for name, _ in sections], [report_instructions.PREAMBLE, "Conventions", "Code shape"])
        self.assertEqual(sum(chars for _, chars in sections), os.path.getsize(path) - 2)  # two split newlines


class SkillsReportTest(TranscriptCase):
    def test_listing_entries_are_sized_and_grouped_by_plugin(self):
        entries = listing_entries(LISTING)
        self.assertEqual([name for name, _ in entries], ["review", "engineering:debug"])
        self.assertEqual(entries[1][1], len("- engineering:debug: Structured debugging.\n  More detail."))
        self.assertEqual([plugin_of(name) for name, _ in entries], [NO_PLUGIN, "engineering"])

    def test_skill_calls_and_loaded_bodies_are_counted(self):
        work = [line for n in range(MIN_WORKING_REQUESTS) for line in (prompt("go"), assistant(f"w{n}"))]
        self.write("proj/s1.jsonl", [attachment("skill_listing", rendered=LISTING, content=LISTING), *work])
        self.write("proj/s1/subagents/agent-a.jsonl", [
            prompt("brief"),
            assistant("r1", model=ASTRA, tools=[tool_use("t1", "Skill", skill="engineering:debug")]),
            tool_result("t1", "Launching skill"),
            prompt("Base directory for this skill: /x/skills/debug\n\n" + "d" * 3_000, meta=True),
            assistant("r2", model=ASTRA),
            prompt("next"), assistant("r3", model=ASTRA),
        ])
        sessions = self.load()
        self.assertEqual(dict(skill_calls(sessions)[UsageGroup.GATEWAY_SUB]), {"engineering:debug": 1})
        body = skill_bodies(sessions)["debug"]
        self.assertEqual((body.loads, body.largest_chars > 3_000), (1, True))
        self.assertGreater(body.reread_tokens, 2 * 3_000 / 4)  # carried by r2 and r3
        text = report_skills.render(ReportContext(claude_projects=self.root))
        self.assertIn("Listed skills never called with the Skill tool: 1 of 2", text)
