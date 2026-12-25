# Phase 2 — Background worker reliability

## Scope

Work was performed on `phase-2-worker-hardening`. The `main` branch and both
Phase 1 commits remain intact. No database schema, publishing, paid-provider,
Windows startup registration, or Google Flow workflow changes were made.

## Changes

- Worker startup and shutdown are synchronized. A timed-out stop returns `False`
  and retains the live thread reference. A stopping worker cannot be restarted
  until it exits.
- Local OS locks prevent duplicate background workers and concurrent execution
  of the same job. Control requests are persisted beside the local database and
  applied by the job owner at a checkpoint. Interrupted stage records and
  outstanding requests are reconciled on recovery.
- Pause and stop interrupt cancellable media subprocesses. Resuming restarts the
  interrupted stage. Completed local files are published by atomic rename, so a
  partial output is not exposed as a completed video.
- Desktop actions that process files or advance jobs run outside the Qt thread.
  Results return through Qt signals. Shutdown polls for background work without
  blocking the window.
- PySide6 is pinned to `6.12.1` in both dependency declarations. The Windows
  Python 3.12 lock file records exact versions from the verified environment.

## Test results

| Run | Result |
| --- | --- |
| Existing suite before changes | 11 passed, 1 warning, 209.47 s |
| New reliability tests, final targeted run | 8 passed, then one recovery test added |
| Full final suite | **20 passed, 1 warning, 281.18 s** |
| Final offscreen launcher checks | Visible and minimized modes passed, worker running and clean exit |
| Dependency check with separate Qt installation | No broken requirements |

The nine new tests cover active-job pause and stop, resume at the same stage,
global pause/resume, cancellation of a real FFmpeg process with preservation of
the previous output, shutdown timeout, duplicate ownership, recovery of a
pending control at a gate, repeated controls, thread cleanup, and Qt responsiveness.

The first post-change full run had two failures caused by Windows path length
limits in temporary output names. Shortened names resolved both failures. An
earlier targeted run also exposed the same issue in control-file names, which
were shortened before the final run.

The remaining warning is the existing Starlette deprecation of the `httpx` test
client. Tests used isolated source copies, SQLite databases and local storage.
PySide6 was supplied from the separate Phase 1 verification directory. The
original `.venv` still lacks PySide6; use the lock file in a fresh environment
for normal desktop use.

## Evidence and limits

Logs and JUnit results are in the Phase 1 backup directory under
`phase2-before/`, `p2after/`, and `p2final/`. The final launcher logs are
`p2-launcher-visible.log` and `p2-launcher-minimized.log`.

Locks coordinate processes on one machine sharing the same database directory.
They do not provide distributed locking for remote databases. Non-FFmpeg work
cooperates at workflow checkpoints and may finish its current blocking call
before stopping. Physical tray interaction and Windows logon startup were not
tested. Phase 3 has not begun.
