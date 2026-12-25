# agent-usage-analytics

Read-only reports on where coding-agent tokens go on this machine: Claude Code
transcripts, Codex rollouts and RTK's command log. Standard library only; works
on the system Python 3.9 and newer. Nothing here writes to the logs it reads.

A separate private service prices gateway turns for CodexBar. This repo is for
ad-hoc analysis and shares no code with it, but both read the same transcripts
and follow the same request de-duplication rule.

## Commands

- `python3 -m usage_analytics <report>`: print one report. Reports: `totals`,
  `growth`, `composition`, `instructions`, `skills`, `handoffs`, `stop-hooks`,
  `rtk`, `codex`, `calibration`, or `all`.
- `--since YYYY-MM-DD` / `--until YYYY-MM-DD`: limit to a UTC date range, both
  days included.
- `--claude-projects`, `--codex-sessions`, `--rtk-history-db`, `--repos-root`:
  point at other copies of the logs. `--codex-sessions` replaces both Codex
  directories and can be repeated.
- `python3 -m unittest`: run the tests.

## Contracts

| Path | Caller | Owner |
| --- | --- | --- |
| `python3 -m usage_analytics` | Shell users and documented report commands | `usage_analytics/__main__.py`, `usage_analytics/cli.py` |

## Where things live

- `usage_analytics/data_paths.py`: default log and config locations, handoff
  directory name, project-label shortening, and `root_paths`, which every reader that
  takes one directory or several passes them through.
- `usage_analytics/transcript_records.py`: parses transcript JSONL into typed
  records; owns the record dataclasses and the tool, attachment and system
  kind names.
- `usage_analytics/request_turns.py`: one `Turn` per API request with the
  `ContextItem`s added before it; `Session`, `DateWindow`, `CountingRule`
  (the one definition of "counted"), `load_sessions`, `counted_turns`, `latest_working_session`.
- `usage_analytics/context_carry.py`: `CarryIndex`, how many later requests
  re-read content added at a given point (stops at compaction).
- `usage_analytics/context_sources.py`: the `Source` enum and `classify`, which
  names what a context item is (config file, skill, shell output, ...).
- `usage_analytics/usage_groups.py`: `UsageGroup` (Claude or gateway, main or
  subagent).
- `usage_analytics/model_names.py`: gateway-model test and model family names.
- `usage_analytics/token_rates.py`: characters-per-token constants.
- `usage_analytics/date_buckets.py`: reads timestamps as UTC (`parse_utc`,
  `utc_day`); week and month buckets.
- `usage_analytics/text_report.py`: token formatting and text tables.
- `usage_analytics/reports/context.py`: `ReportContext`, the paths and lazily
  loaded sessions every report receives.
- `usage_analytics/reports/`: report modules with data functions plus
  `render(context) -> str`, and their report-local support modules.
- `usage_analytics/reports/codex_forks.py`: marker-filtered Codex rollout reader
  (`read_rollouts`, which drops copies), parent and history metadata, and
  `RolloutLineage`: a session's history across its files, matching replay prefixes
  and rewritten-burst fallback.
- `usage_analytics/cli.py`: argument parsing and the report registry.
- `tests/transcript_fixtures.py`: builders for synthetic transcript lines and
  the `TranscriptCase` base class.

## Facts that are easy to get wrong

- One response is written as several transcript lines sharing a `requestId`.
  Take the whole usage block from the line with the highest output. A per-field
  maximum double counts input, because the gateway's first line reports all
  input as uncached.
- Resumed and forked sessions copy earlier lines into a new file, with their ids
  and timestamps. `CountingRule` counts only the original of an event, and only
  inside the date range. The original is the earliest copy, then one without
  Claude Code's `forkedFrom` mark, then the one with less before it, then the one
  in the shorter transcript; file order never decides unless all of those tie.
  An event without an id is never taken for a copy.
- Compare dates through `date_buckets`, never by slicing a timestamp: an offset
  can put it on another UTC day. An event with no readable timestamp counts only
  when no range is given.
- A figure that counts events (requests, content added,
  reads, loads, calls, hook runs) takes counted ones only: `Turn.counted`,
  `counted_turns` or `Session.stop_hook_runs`, never `transcript.records`.
- Uncounted turns still matter as context: counted requests re-read what they
  added (`CarryIndex`), and they are the "before" that a cache miss, repeated
  file load, `rtk proxy` rerun or calibration pair is judged against.
- Content is dated by the first request that included it, a Stop-hook run by its
  own timestamp, and a blocked stop by the request that carried its feedback. Sums
  must be additive: the parts of a split range add up to the whole. (Counts of
  transcripts and sessions are not; one can fall in both parts.)
- "Input" in every report means input + cache writes + cache reads for a
  request, summed over requests. Content added once is re-read by every later
  request, so a source's share depends on session length as much as its size.
- Thinking tokens stay in context on Opus and Fable; they are part of output
  when produced and input on every later request until compaction.
- Per-source figures are estimates: transcripts give exact tokens per request
  but only characters per piece of content. Rerun `calibration` before
  trusting shares for a new model family.
- The "tool definitions and anything unmeasured" row is what is left after
  measured content. Tool schemas are not in the transcripts.
- Gateway cache figures are whatever the gateway reported, not OpenAI's
  billing view.
- RTK logs the full raw output of a command as its baseline, even when the
  command was piped through `head` or would have been truncated by Claude
  Code. The `rtk` report shows a second figure with both sides capped at the
  30,000-character Bash output limit.
- Only an earlier call the RTK hook rewrote, or one typed as `rtk <command>`, can
  make an `rtk proxy` call a rerun. A bypass or a command RTK never touched
  cannot, though each uses up a place in the look-back.
- Codex `token_count` events are cumulative per rollout, and `input_tokens` there
  already includes cached input. The counters can drop mid-session, so usage is the
  sum of the increases between snapshots, each dated by its own event; at a drop, the
  snapshot's `last_token_usage` is what it adds. Never subtract one counter from
  another across a session. The Codex report detects forks from the first
  `session_meta.payload.forked_from_id` or
  `session_meta.payload.source.subagent.thread_spawn.parent_thread_id`, matching
  parents by `session_meta.payload.id`. Self-references are ignored. It skips leading
  per-request usage matching the parent's raw stream only up to the child's metadata
  timestamp, then subtracts the cumulative counters at the end of that replay. A
  replay can leave out some of the parent's requests; after such a gap the cumulative
  total must match as well. The child's date and first-request size come from its own
  usage. Replayed events are stamped with the fork time but carry the parent's older
  weekly-limit readings, so their readings are skipped too. Missing or unanchored
  parents use ccusage's dense rewritten-burst heuristic: at least two opening usage
  events, with gaps no greater than one second, ending at the first longer pause.
- Codex moves a rollout from `~/.codex/sessions/YYYY/MM/DD/` to the flat
  `~/.codex/archived_sessions/`, and forks and resumes cross between them, so always
  read both (`data_paths.CODEX_SESSION_DIRS`) through `read_rollouts`. It drops a
  rollout when the usage events of another file of the same session id begin with all of
  its own, comparing only timestamps and the four `TOKEN_FIELDS` of the cumulative and
  last-request usage. Neither the
  path nor the id alone decides: one id can own several files that are not copies.
  Rollouts without an id are never taken for copies.
- A Codex rollout can open with another rollout's cumulative total and no replay.
  `session_meta.payload.history_base` (`thread_id`, `end_ordinal_exclusive`) then
  names the history; after a resume in a new file its `thread_id` is the session's
  own id, so one id can own several rollouts. The `ordinal` on each log line counts
  on across those files. `RolloutLineage` joins them, cutting each file at the
  ordinal the next one goes on from (by time if the lines or the `history_base` lack it), and matches a
  fork's replay against every file's history, keeping the longest match. The total of
  the last replayed request is the rollout's known starting counter; the next
  snapshot adds its increase over it, whether or not it records its last request.
  With no such counter (no replay, or one that ends without a total), the first
  snapshot of a rollout with a `history_base` or a parent adds only its
  `last_token_usage` (nothing if that has no input count). This is decided from the
  rollout's own metadata, not by finding the parent, which may be archived or
  deleted. With neither, the opening total is the session's own: an unexplained
  balance is not evidence of inheritance.
- Some Claude Code transcripts contain only the initial all-uncached usage
  block for models served through a gateway. Choosing the block with the most
  output fixes repeated lines when a final block exists; it cannot recover a
  final block that was never saved. See README's log-counting traps.
- `instructions` and `skill_listing` attachments after the first one in a
  session are deltas. "What is loaded today" tables read the first ones from
  the latest main session with at least five requests.

## Working agreements

- Keep reports read-only. Open SQLite databases with `mode=ro`.
- New shared helpers get a line in the map above in the same change.
