# agent-usage-analytics

Reports on where coding-agent tokens go on this machine, built from logs the
tools already keep:

- Claude Code transcripts in `~/.claude/projects`
- Codex rollouts in `~/.codex/sessions`
- RTK's command history in `~/Library/Application Support/rtk/history.db`

Everything is read-only and uses only the Python standard library.

## Usage

```sh
cd ~/dev/agent-usage-analytics
python3 -m usage_analytics totals
python3 -m usage_analytics all --since 2026-09-28
```

| Report | What it answers |
|---|---|
| `totals` | Input and output by group (Claude or gateway, main session or subagent), week, project, largest sessions, and subagent runs. |
| `growth` | How large requests get, how much earlier thinking is re-read, and cache misses by cause. |
| `composition` | What the input was made of: file reads, shell output, instruction files, skill listing, and so on. |
| `instructions` | Size of each instruction file and `CLAUDE.md` section, and how often a project file is loaded more than once. |
| `skills` | Size of the skill listing by plugin, which skills are called and by whom, and the cost of loaded skill bodies. |
| `handoffs` | Reads, shell commands and writes on `.agent/handoffs` notes. |
| `stop-hooks` | Stop-hook runs, blocked stops, and the extra requests they caused. |
| `rtk` | RTK's claimed saving against a figure capped at what could reach the model, plus `rtk proxy` bypasses. |
| `codex` | Codex totals by week, cache rate, first-request size by month, and weekly-limit readings. |
| `calibration` | Characters per token measured from the transcripts, to check the constants in `token_rates.py`. |

## Reading the numbers

"Input" is everything sent to a model for a request (uncached input, cache
writes and cache reads), summed over every request. A file that is loaded once
is counted on each later request that still has it in context, because that is
how it is paid for.

Totals are exact. Anything attributed to one piece of content is an estimate,
because transcripts record characters per piece of content and tokens only per
request. The conversion rates are measured from the transcripts themselves;
see `AGENTS.md` for the other caveats.

## Tests

```sh
python3 -m unittest
```
