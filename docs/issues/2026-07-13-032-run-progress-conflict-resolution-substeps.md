---
date: 2026-07-13
sequence: 032
slug: run-progress-conflict-resolution-substeps
status: open
wayfinder: grilling
parent: 2026-07-13-028-run-progress-status-wayfinder-map
assignee: lemonade-updater
blocked_by:
  - 2026-07-13-030-run-progress-channel-architecture
---

# Conflict-resolution sub-steps (per file, attempt N/15, retries)

## Question

Decide how the LLM rebase-conflict resolution loop renders as live sub-steps
under the Rebase stage, so the operator sees what the opaque LLM loop is doing
at each moment.

Resolve:

1. **Signals needed.** What does the resolver loop (`resolver/run.py`,
   resolver/run.py ~174, and the resolver client) currently emit, and what new
   progress signals are required to show: which conflicted file is being
   worked (`Resolving src/x.py`), the attempt number within the per-conflict
   budget (`attempt 2/15`), and the verification-gate retry (`retry 1/2`)?
   Ground in the inventory from 029.

2. **Sub-step shape.** Per-conflict sub-steps nested under the Rebase step,
   each with its own spinner/elapsed; how attempt/retry counters display; how
   a resolved-vs-failed conflict is marked. Confirm this fits the
   stages + key sub-steps granularity settled for the destination.

3. **Wiring.** Where the `progress` calls are placed relative to the resolver
   loop (per 030's channel decision) — inside `resolver/run.py`, or surfaced
   by the orchestrator observing resolver outcomes? Decide the seam, mindful
   that the resolver is its own sub-package.

4. **Skipped/clean rebase.** How a conflict-free rebase renders (single quick
   sub-step or none).

HITL grilling; pairs with the taxonomy from 029 and the channel from 030.
