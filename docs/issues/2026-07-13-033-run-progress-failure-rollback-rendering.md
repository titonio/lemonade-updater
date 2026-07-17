---
date: 2026-07-13
sequence: 033
slug: run-progress-failure-rollback-rendering
status: open
wayfinder: grilling
parent: 2026-07-13-028-run-progress-status-wayfinder-map
assignee: lemonade-updater
blocked_by:
  - 2026-07-13-030-run-progress-channel-architecture
---

# Failure & rollback rendering

## Question

Decide how verification-gate failures and the Rollback that follows render in
the live step list, so a failed `run` is legible at a glance and the operator
knows a rollback happened.

Resolve:

1. **Gate failure.** When Gate A/B/C fails (`GateError`, errors.py:60), the
   active step should mark failed (not succeed) and show the failure stage.
   Decide the marker and whether the step stays expanded to reveal the failure
   tail (per 031's capture mechanism).

2. **Rollback as a step.** CONTEXT.md defines Rollback as restoring the prior
   Backup (image retag + branch `git reset --hard` + bundle restore). Decide
   whether Rollback appears as its own step after a gate failure, with its own
   sub-steps (image retag, branch restore), and how partial/failed rollback
   (`RollbackError`, errors.py:70) is shown.

3. **Abort / no-op.** How an early abort (preflight, config error) and a
   "nothing to do" short-circuit render — a single failed/aborted line, not a
   half-drawn step list.

4. **Final outcome.** How the closing line ties to the existing operator
   summary (`log.emit_summary` / `format_summary_line`) so stderr progress and
   the run-log summary agree.

HITL grilling; depends on the channel architecture (030) and the capture
mechanism (031).
