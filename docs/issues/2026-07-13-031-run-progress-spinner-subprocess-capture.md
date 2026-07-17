---
date: 2026-07-13
sequence: 031
slug: run-progress-spinner-subprocess-capture
status: open
wayfinder: prototype
parent: 2026-07-13-028-run-progress-status-wayfinder-map
assignee: lemonade-updater
blocked_by:
  - 2026-07-13-030-run-progress-channel-architecture
---

# Spinner + live subprocess capture to the run log file

## Question

Design (and prototype) how the long build stages (`cmake --build` Gate A,
`docker build` Gate B, `docker compose up` Gate C) show a live spinner on
stderr while their raw stdout/stderr are captured live into the run log file,
with a tail shown on failure. Prototype a concrete, rough artifact to react
to (a small stub / script exercising the mechanism), linked from the
resolution comment.

Resolve:

1. **Capture mechanism.** How to run the subprocess so its output streams to
   the run log file in real time (threads reading pipes? `subprocess` with
   redirected fds?) while the orchestrator drives a `rich` spinner for that
   step. Keep it dependency-light (stdlib + `rich`), no new heavy deps.

2. **Spinner lifetime.** Start the spinner when the step begins, stop/succeed
   it on clean exit, and on non-zero exit stop it and print the **last N lines**
   of the captured output plus the run-log path so the operator can inspect.

3. **Log-file target.** Reuse the existing per-run log path
   (`cli._do_run`'s `run_log_path`, `logs/run-*.log`) — confirm the captured
   subprocess output appends there alongside the buffered JSON events, or
   whether a separate side file is cleaner. Note any interaction with
   `_RunLogCapture._flush` ordering.

4. **Non-TTY.** When stderr is not a TTY (034), the spinner is suppressed;
   confirm the capture-to-log still happens so the failure tail is available.

This is a HITL prototype ticket — produce a cheap artifact, do not fully
implement the pipeline.
