# Raw Run logs

Each Run’s execution view provides a read-only stdout/stderr viewer for native errors, unknown receipts and incomplete execution, without opening a PTY or dispatching again.

- Opening reads once. Subsequent reads continue from the service’s byte offset, at most 32 KiB per UI request, replacing the display rather than accumulating complete logs.
- Restart reading clears the display and offset. Switching stream/task/Run never mixes old content. Closing the viewer or leaving the task does not cancel native processes.
- Missing logs and existing empty files are distinct. Reaching the current end of an active Run does not mark EOF. Read errors remain explicit; only user action retries.
- Render logs as text, never HTML, scripts or terminal instructions. Sequential chunks retain UTF-8 decoder state. Invalid UTF-8 may display replacement characters; SDK/API base64 preserves original bytes.
- PTY stdout comes from `stdout.terminal`, with native stderr merged into that PTY. An absent separate stderr file is reported missing. Runtimes/programs that produce no process logs receive no fabricated output.

Log content, EOF and exit codes do not establish the user’s outcome. Structured Run receipts and per-criterion Task acceptance remain authoritative.

## SDK

```python
import base64
from praxismesh.sdk import Platform

with Platform('/path/to/selected/data-home') as platform:
    chunk = platform.run_logs('run_ID', stream='stderr', offset=0, limit=32768)
    if chunk['available']:
        raw_bytes = base64.b64decode(chunk['data'], validate=True)
        # Request the next chunk explicitly at offset=chunk['next_offset'].
```

`stream` accepts `stdout/stderr`; `offset` is a nonnegative **byte** offset; `limit` is 1..65536. Offsets beyond the current file end are rejected rather than silently skipping gaps; callers may restart reading. Unknown Runs remain errors.

## Authenticated API

```text
GET /api/tasks/{task_id}/runs/{run_id}/logs?stream=stdout&offset=0&limit=32768
```

Retains workbench Bearer/short-session, Host, Origin and no-cache policy, accepting no arbitrary paths. The Run must belong to the URL Task; this ownership check does not change trusted same-account host boundaries.

```json
{"run_id":"run_ID","stream":"stdout","available":true,"data":"aGVsbG8K","encoding":"base64","offset":0,"next_offset":6,"eof":true}
```

Missing files return `available=false` and empty `data`, not an apparently existing empty log. `eof` describes Run terminal state/chunk position and does not replace availability. Invalid query parameters return 422, beyond-end offsets 400 and cross-Task access 403. Unsafe/unreadable logs return controlled errors without host paths.

Paths derive only from registered Run identity and fixed filenames, never receipt `stdout_path/stderr_path`. The existing PTY replay reader rejects symlinks at every level, hard links and nonregular files, opens nonblocking and bounds each read. This prevents arbitrary HTTP file reads; it is not an OS sandbox between processes sharing a Unix user.

## Verification and references

```bash
python -m pytest tests/test_run_logs.py tests/test_terminal_sdk.py tests/test_terminal_api.py -o addopts= -q
npm --prefix apps/web run test:browser -- tests/run-logs.spec.ts tests/task-actions.spec.ts tests/terminal.spec.ts
```

Temporary databases and actual local synthetic processes cover authenticated HTTP → Run → logs → browser. They establish neither real model nor production-instance acceptance. Existing services need no restart for source tests.

The design references [StateSet absolute byte offsets](https://docs.stateset.com/api-reference/sandbox/sandbox-by-processes-by-logs-get) and [Dory output/gap semantics](https://dory.run/docs/stream-exec/). Bounded offsets/base64 reuse private logs and authenticated APIs without another logging service, dependency or replay mechanism. Removing the viewer requires only UI/API removal; original Runs, logs and PTY replay remain intact.
