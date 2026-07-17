---
date: 2026-07-13
sequence: 030
slug: run-progress-channel-architecture
status: closed
wayfinder: grilling
parent: 2026-07-13-028-run-progress-status-wayfinder-map
assignee: lemonade-updater
blocked_by:
  - 2026-07-13-029-run-progress-event-inventory
---

# Progress-channel architecture: separate sink vs. teeing the capture

## Question

Decide how the live stderr progress is produced, given that
`workflow._RunLogCapture` (workflow.py:151) replaces `log.emit` with a buffer
flushed only at run end. The structured JSON-lines stream is therefore
unavailable for live display, so we must choose the channel the orchestrator
drives.

Resolve:

1. **Separate `progress` sink vs. tee.** Option A: a new module
   (`lemonade_updater/progress.py`) exposing `step_started/step_done/
   substep/update` that writes live to stderr via `rich`, called directly by
   the orchestrator and stage functions. Option B: augment `_RunLogCapture`
   to also forward captured events to a live stderr renderer (so progress is
   derived from the structured stream). Recommend A — keeps the buffered
   structured log untouched and decouples progress from event vocabulary.
   Settle the choice and the rationale.

2. **Call-site placement.** Where do the `progress` calls live? Directly in
   `workflow.run_workflow` at stage transitions, or threaded through
   `git_ops`/`build`/`deploy`/`smoke`/`backup` so each owns its own step?
   Decide the seam and whether stage functions need a `progress` parameter or
   a module-level singleton.

3. **Stderr ownership.** Confirm the sink writes to `sys.stderr` (never
   stdout), and that the `rich` console targets stderr so it coexists with the
   JSON-lines on stdout and the run-log file on disk.

4. **Lifecycle.** How the sink is created/entered in `cli.run` (before
   `run_workflow`), how it learns TTY-vs-not (feeds 034), and how it is torn
   down / flushed on success, failure, and `KeyboardInterrupt`.

This is the HITL architecture decision that unblocks 031–034; resolve it
before those.

## Resolution

Settled as four locked decisions (grilled HITL, 2026-07-13):

1. **Separate `progress` sink (Option A), not a tee.** New module
   `lemonade_updater/progress.py` exposing `step_started` / `step_done` /
   `substep` / `update`, writing live to stderr via `rich`. The buffered
   structured `log.emit` stream (`_RunLogCapture`) stays untouched and
   out of scope to change. Rationale: Option B would mutate the
   buffer-everything contract the summary-line prepend depends on; and
   leaf modules emit nothing today, so there's no structured vocabulary to
   derive progress from for most stages. The `rocmfp4.py` out-of-order
   streaming is the cautionary example of mixing channels.

2. **Call-site placement: orchestrator-owned stages + leaf-owned sub-steps,
   via a module-level singleton.** `run_workflow` emits `step_started` /
   `step_done` at each of the 8 pipeline-stage transitions; the leaf
   modules (`git_ops`/`build`/`deploy`/`smoke`/`backup`/`rocmfp4`) emit
   their own `substep` / `update` where they do long work. No `progress`
   parameter is threaded — it's reached as a module attribute, mirroring
   how `log.emit` is used today.

3. **Stderr ownership.** The sink builds a single `rich.console.Console(
   stderr=True, ...)` and renders exclusively to `sys.stderr`. `stdout`
   stays the JSON-lines structured stream + run-log file; the plain-line
   fallback (non-TTY, feeds 034) also targets stderr.

4. **Lifecycle.** The sink is created/entered in `cli.run` (before
   `run_workflow`, outside `_RunLogCapture`) as a context manager. TTY-vs-
   not is read once at construction (feeds 034). Teardown via `__exit__`
   covers all paths: success marks the final stage done + flush; failure
   marks the current step failed (rich red) + flush before re-raising;
   `KeyboardInterrupt` at the `cli.run` boundary prints "interrupted at
   <stage>" to stderr and closes the renderer cleanly.
