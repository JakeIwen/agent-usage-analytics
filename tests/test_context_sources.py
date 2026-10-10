import os

from tests.transcript_fixtures import TranscriptCase, assistant, attachment, prompt, tool_result, tool_use
from usage_analytics.context_sources import Source, classify
from usage_analytics.data_paths import CLAUDE_HOME, GLOBAL_CLAUDE_MD, HOME


class ContextSourcesTest(TranscriptCase):
    def sources_before_request(self, entries, request_index=0):
        self.write("proj/s1.jsonl", entries)
        (session,) = self.load()
        return [part for item in session.turns[request_index].added for part in classify(item)]

    def test_start_instructions_are_split_by_file(self):
        files = [
            {"path": GLOBAL_CLAUDE_MD, "content": "a" * 1000},
            {"path": os.path.join(CLAUDE_HOME, "RTK.md"), "content": "b" * 100},
            {"path": os.path.join(CLAUDE_HOME, "projects", "-x", "memory", "MEMORY.md"), "content": "m" * 40},
            {"path": os.path.join(HOME, "AGENTS.md"), "content": "h" * 20},
            {"path": "/repo/AGENTS.md", "content": "c" * 150},
        ]
        parts = self.sources_before_request([
            attachment("instructions", rendered="x" * 1400, files=files), assistant("r1"),
        ])
        self.assertEqual(parts, [
            (Source.GLOBAL_CLAUDE_MD, 1000),
            (Source.GLOBAL_RTK_MD, 100),
            (Source.AUTO_MEMORY, 40),
            (Source.HOME_AGENTS_MD, 20),
            (Source.PROJECT_INSTRUCTIONS, 150),
            (Source.INSTRUCTIONS_WRAPPER, 90),
        ])

    def test_tool_results_are_named_by_what_was_read_or_run(self):
        parts = self.sources_before_request([
            prompt("go"),
            assistant("r1", tools=[
                tool_use("t1", "Bash", command="git status"),
                tool_use("t2", "Bash", command="ls"),
                tool_use("t3", "Read", file_path="/repo/.agent/handoffs/plan.md"),
                tool_use("t4", "Read", file_path="/repo/AGENTS.md"),
                tool_use("t5", "Read", file_path="/repo/src/app.py"),
            ]),
            attachment("hook_success", toolUseID="t2", stdout="RTK auto-rewrite"),
            *[tool_result(f"t{n}", "x" * n) for n in range(1, 6)],
            assistant("r2"),
        ], request_index=1)
        self.assertEqual(parts, [
            (Source.SHELL_PLAIN, 1),
            (Source.SHELL_RTK, 2),
            (Source.HANDOFF_READS, 3),
            (Source.INSTRUCTION_READS, 4),
            (Source.FILE_READS, 5),
        ])

    def test_injected_text_is_a_skill_body_only_when_it_names_its_skill_directory(self):
        parts = self.sources_before_request([
            prompt("Base directory for this skill: /x/skills/review\n\n# Review", meta=True),
            prompt("<local-command-stdout>done</local-command-stdout>", meta=True),
            attachment("hook_additional_context", rendered="y" * 30,
                       content=["Contents of /repo/AGENTS.md:\n\n# Repo"]),
            attachment("prompt_snapshot", systemPrompt="s" * 70),
            assistant("r1"),
        ])
        self.assertEqual([source for source, _ in parts], [
            Source.SKILL_BODIES, Source.INJECTED_TEXT, Source.INJECTED_INSTRUCTIONS, Source.SYSTEM_PROMPT,
        ])
        self.assertEqual(parts[-1], (Source.SYSTEM_PROMPT, 70))
