# agent-usage-analytics

Reports on where coding-agent tokens go on this machine, built from logs the
tools already keep:

- Claude Code transcripts in `~/.claude/projects`
- Codex rollouts in `~/.codex/sessions`
- RTK's command history in `~/Library/Application Support/rtk/history.db`

Everything is read-only and uses only the Python standard library, Python 3.9+.
Reports print to stdout; they do not modify the source logs. No install or build
step is required. Gateway groups mean models served through a gateway.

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

Totals describe the recorded counters, subject to the two traps below; they are
not independently verified usage or billing totals. Anything attributed to one
piece of content is an estimate, because transcripts record characters per
piece of content and tokens only per request. The conversion rates are measured
from the transcripts themselves; see `AGENTS.md` for the other caveats.

## Two log-counting traps

**Forked Codex subagents inherit cumulative usage.** A child's rollout can start
with the parent's running token total. Adding the final counter from every file
counts that inherited history again. This independently confirms a known,
widely reported Codex logging behavior, tracked in open [openai/codex
#35463](https://github.com/openai/codex/issues/35463). ccusage addressed replayed
subagent history in [PR #1218](https://github.com/ccusage/ccusage/pull/1218) and
`forked_from_id` sessions in [PR #1369](https://github.com/ccusage/ccusage/pull/1369).
The `codex` report now detects those parent relationships, skips the child's
matching leading usage history up to the fork, and subtracts its inherited
counters. If the parent is missing or cannot anchor the prefix, it uses ccusage's
heuristic for a dense opening burst of rewritten timestamps; without that
evidence it keeps the usage. To reproduce on logs, identify a fork through its
`session_meta` parent relationship, compare its opening `total_token_usage` with
the parent's counter at the fork, then compare the sum of final counters with the
parent total plus only the child's new usage. Deduping Claude `requestId` values
is separate and does not correct Codex rollouts.

**Final gateway usage was missing from many Claude Code records.** In the log
sample that prompted this analysis, Claude Code saved final usage for only about
a third of gateway worker requests. The rest retained the initial all-uncached
block, skewing the cache split and omitting final output counts. That fraction
describes the observed sample, not a guarantee about other versions or runs.
To reproduce, group assistant lines by `requestId`, compare initial and final
usage blocks, and match requests against an independent final-usage record when
available. An all-uncached block alone does not prove the final record is missing.
The parser takes the whole block with the highest output count; per-field maxima
would double-count input. It cannot reconstruct a final block that was not saved.

[Synthetic reproductions](docs/counting-traps.md) exercise both cases through
the current parsers without private logs. They show the corrected Codex count
and the effect of missing gateway records; they do not establish the historical
one-third frequency.

## Tests

```sh
python3 -m unittest
```

## License

[MIT](LICENSE).
