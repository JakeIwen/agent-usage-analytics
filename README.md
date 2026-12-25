# agent-usage-analytics

Reports on where coding-agent tokens go on this machine, built from logs the
tools already keep:

- Claude Code transcripts in `~/.claude/projects`
- Codex rollouts in `~/.codex/sessions` and `~/.codex/archived_sessions`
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

`--since` and `--until` name the first and last UTC day to include. Requests are
dated by their own timestamp, and content, file reads and skill loads by the
first request that included them. Within a range:

- "Input tokens" for a source covers every request in the range, including what
  those requests re-read from before it. A source can therefore show input with
  nothing "added once", and a skill body or handoff note input with no loads.
- "Added once" is what entered the context in the range. "Re-read" is how many
  requests in the range included each token on average, whenever it was added.
- An instruction file loaded in the range is a repeat if the same transcript had
  already loaded it, even before the range.
- A blocked stop is dated by the request that carried its feedback, and each
  extra request by its own timestamp. A stop blocked before the range is listed,
  but not counted, if it caused requests inside it.
- Codex usage in a session that crosses the range is the part inside it. The
  weekly table puts all of that part in the week it starts in. Median
  first-request sizes use only sessions whose first request is in the range and has a
  known size.
- Tables of the current setup ignore the range: files and notes on disk, and the
  instruction files and skill listing of the latest main session.

A resumed or forked session's transcript opens with a copy of earlier lines.
Copied requests, content, loads and hook runs are counted once, in the original
session. Anything logged without a readable timestamp counts only when no range
is given, and shows as "(no date)".

Codex rollouts are read from the active and the archived directory together, so
archiving a session changes no figure. A rollout found twice, in either or both, is
counted once: it is a copy if the usage events of another file of the same session id
begin with all of its own. Usage events are the same if their timestamps and their input,
cached input, output and reasoning counts are, both the cumulative ones and the last
request's; nothing else in the log, such as a limit reading, is compared. `--codex-sessions DIR` reads `DIR`
instead of both; repeat it to read several.

Codex's cumulative counters sometimes drop inside a session, usually because
they restart from zero. The `codex` report adds up what each request added on
both sides of a drop, so a session's total can exceed its final counter.

The `rtk` report calls an `rtk proxy` command a rerun when one of the session's
previous six Bash calls ran the same command through the filter: one the RTK hook
rewrote, or one typed as `rtk <command>`. An earlier `rtk proxy` call takes up a
place in those six but cannot make a later one a rerun.

Totals describe the recorded counters, subject to the two traps below; they are
not independently verified usage or billing totals. Anything attributed to one
piece of content is an estimate, because transcripts record characters per
piece of content and tokens only per request. The conversion rates are measured
from the transcripts themselves; see `AGENTS.md` for the other caveats.

## Two log-counting traps

**Forked Codex subagents inherit cumulative usage.** A child's rollout can start
with the parent's running token total, so adding the final counter from every
file counts that inherited history again. This is a known Codex logging
behavior, tracked in [openai/codex
#35463](https://github.com/openai/codex/issues/35463); ccusage handles replayed
subagent history in [PR #1218](https://github.com/ccusage/ccusage/pull/1218) and
`forked_from_id` sessions in [PR #1369](https://github.com/ccusage/ccusage/pull/1369).
The `codex` report detects those parent relationships, skips the child's matching
leading usage history up to the fork, and subtracts its inherited counters. The
replay can leave out some of the parent's requests; an event after such a gap is
still replayed if its cumulative total is the parent's too. If the parent is missing
or cannot anchor the prefix, it uses ccusage's heuristic for a dense opening burst of
rewritten timestamps.

A fork can also carry the parent's running total without replaying anything, and
so can a session resumed in a new file; Codex then names the earlier history in
`session_meta.history_base`. After a replay the starting counter is known, namely the
total of the last replayed request, and every later event adds its increase. When a
session names a parent or a history but no replay gives that counter, its first
usage event adds only its own `last_token_usage`, and later events add their
increases. The rest of the opening total belongs to the earlier
session and is counted there, or not at all if that session's log is gone. If such a
first event has no `last_token_usage` input, it adds nothing, because its own share
cannot be told from the inherited one. A session that names no earlier history
keeps its whole opening total. One overcount remains possible: a single
replayed event that matches neither the parent's opening usage nor a burst counts
as the child's own request.

To reproduce on logs, identify a fork through its
`session_meta` parent relationship, compare its opening `total_token_usage` with
the parent's counter at the fork, then compare the sum of final counters with the
parent total plus only the child's new usage. Deduping Claude `requestId` values
is separate and does not correct Codex rollouts.

**Final gateway usage was missing from many Claude Code records.** In one log
sample, Claude Code saved final usage for only about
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
