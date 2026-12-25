# Reproducing the counting traps

From the repository root, run each Python block with Python 3.9 or newer.
They reuse the suite's synthetic record builders, write only temporary fixtures
and call the real report parsers. No account or private logs are needed.

## Inherited Codex counters

The parent has used 1,000 input tokens at the fork and finishes at 1,500. The
child inherits 1,000 and adds 200. Actual new usage across both is 1,700; summing
their final counters gives 2,700. The report removes the replayed prefix and
returns 1,700. The README links the upstream reports of this logging behavior.

```python
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from tests.test_report_codex import token_count
from usage_analytics.reports.codex import read_sessions
from usage_analytics.request_turns import DateWindow

with TemporaryDirectory() as directory:
    for name, parent, start, totals in (
        ("parent", None, "2026-01-01T00:00:00Z", (1000, 1500)),
        ("child", "parent", "2026-01-01T00:01:00Z", (1000, 1200)),
    ):
        events = [{"type": "session_meta", "timestamp": start, "payload": {
            "id": name, "forked_from_id": parent,
        }}]
        # The child replays the first event at the fork. The parent's second
        # request happens after the fork and cannot mask the child's own turn.
        events.extend([
            token_count(start, 1000, totals[0], 0, 0, 0),
            token_count("2026-01-01T00:02:00Z", totals[1] - totals[0], totals[1], 0, 0, 0),
        ])
        Path(directory, name + ".jsonl").write_text(
            "".join(json.dumps(event) + "\n" for event in events))
    sessions, _ = read_sessions([directory], DateWindow())
    reported = sum(session.input for session in sessions)
    naive = 1500 + 1200
    actual = 1500 + (1200 - 1000)
    print(f"naive={naive}; reported={reported}; new usage={actual}; overcount={reported-actual}")
    assert (naive, reported, actual) == (2700, 1700, 1700)
```

Expected: `naive=2700; reported=1700; new usage=1700; overcount=0`.

For a real sample, use the parent relationship and fork point recorded by that
log version. Repeated events and copied history are not new requests. Do not
subtract the first child request's usage as though it were an inherited offset;
establish the counter at the fork before attributing deltas.

A child can also open at the parent's counter without replaying its events; its
`session_meta` then has a `history_base`. There the counter at the fork is the
first event's `total_token_usage` minus its `last_token_usage`, which should equal
one of the parent's own totals.

## Missing final gateway records

Three synthetic requests each start with 1,000 input tokens marked uncached.
Only one receives a final block: 100 uncached, 900 cached, 10 output. The other
two retain their placeholders. This deliberately creates one final record out
of three to demonstrate the consequence; it does not measure a real population.

```python
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from tests.transcript_fixtures import assistant
from usage_analytics.request_turns import counted_turns, load_sessions

with TemporaryDirectory() as directory:
    path = Path(directory, "project", "session", "subagents", "worker.jsonl")
    path.parent.mkdir(parents=True)
    events = []
    for number in range(3):
        request = "request-" + str(number)
        events.append(assistant(request, model="gpt-example",
                                context=(1000, 0, 0), output=0))
        if number == 0:
            events.append(assistant(request, model="gpt-example",
                                    context=(100, 0, 900), output=10))
    path.write_text("".join(json.dumps(event) + "\n" for event in events))
    turns = [turn for _, turn in counted_turns(load_sessions(directory))]
    recorded = [(turn.usage.input, turn.usage.cache_read, turn.usage.output)
                for turn in turns]
    print(recorded)
    assert recorded == [(100, 900, 10), (1000, 0, 0), (1000, 0, 0)]
```

The first tuple preserves the final cache split. The other tuples cannot reveal
the true cache split or output. Summing maxima across the first request's two
blocks would incorrectly count 1,000 uncached plus 900 cached as 1,900 input.
Choosing one complete block avoids that error but cannot repair missing data.

To measure completeness on real logs, deduplicate requests by `requestId` and
compare each request's saved blocks with an independent final-usage record.
Zero output or zero cache reads are clues, not sufficient proof of a missing
final block. Keep sample dates, model names and logging versions with the result;
do not treat the observed fraction as a general rate.
