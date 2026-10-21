import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from usage_analytics.cli import REPORTS


class CliContractTests(unittest.TestCase):
    def test_contract_table_declares_the_public_module_and_real_owners(self):
        root = Path(__file__).resolve().parents[1]
        text = (root / "AGENTS.md").read_text(encoding="utf-8")
        table = text.split("## Contracts", 1)[1].strip().split("\n\n", 1)[0]
        rows = []
        for line in table.splitlines():
            cells = [cell.strip().strip("`") for cell in line.strip().strip("|").split("|")]
            if len(cells) == 3 and cells[0] not in {"Path", "---"}:
                rows.append(cells)
        self.assertEqual(len(rows), 1)
        contract, caller, owners = rows[0]
        self.assertEqual(contract, "python3 -m usage_analytics")
        self.assertTrue(caller)
        for owner in ("usage_analytics/__main__.py", "usage_analytics/cli.py"):
            self.assertIn(owner, owners)
            self.assertTrue((root / owner).is_file())

    def test_report_registry_uses_the_reports_feature(self):
        self.assertTrue(REPORTS)
        for render in REPORTS.values():
            self.assertTrue(render.__module__.startswith("usage_analytics.reports."), render.__module__)

    def test_module_entry_runs_a_report_and_rejects_unknown_reports(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            result = subprocess.run(
                [
                    sys.executable,
                    "-m",
                    "usage_analytics",
                    "totals",
                    "--claude-projects",
                    str(root / "claude"),
                    "--codex-sessions",
                    str(root / "codex"),
                    "--rtk-history-db",
                    str(root / "rtk.db"),
                    "--repos-root",
                    str(root / "repos"),
                ],
                capture_output=True,
                text=True,
                check=False,
            )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue(result.stdout.startswith("Totals\n======\n"))
        self.assertEqual(result.stderr, "")

        invalid = subprocess.run(
            [sys.executable, "-m", "usage_analytics", "not-a-report"],
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(invalid.returncode, 2)
        self.assertIn("invalid choice", invalid.stderr)


if __name__ == "__main__":
    unittest.main()
