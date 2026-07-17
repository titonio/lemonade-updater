---
date: 2026-07-13
sequence: 033
slug: run-progress-backup-substeps
status: open
wayfinder: grilling
parent: 2026-07-13-028-run-progress-status-wayfinder-map
blocked_by:
  - 2026-07-13-030-run-progress-channel-architecture
---

# Backup-capture progress sub-steps

## Question

Decide how the `progress` sink (030) renders the Backup stage's slow
capture work, given research 029 (§3b): `capture_backup` (workflow.py:1153)
emits only the final `ref`; the snapshot work inside `backup.capture_backup`
(backup.py:68) — docker image tag capture + `git bundle` — is silent.

Resolve:

1. **Sub-step split.** What `progress.substep` calls `backup.capture_backup`
   emits: image-tag capture vs. `git bundle` as separate sub-steps, and
   whether the (potentially slow) bundle operation gets a spinner.

2. **Console-up conflict.** The Backup stage currently emits `capture_backup`
   to the buffered `log.emit` stream. Confirm the live sub-steps come from
   the new `progress` sink (stderr) only, leaving the structured event
   untouched (consistent with 030 decision 1).

3. **Orchestrator vs. leaf ownership.** Whether `run_workflow` wraps the
   Backup `step_started`/`step_done` and `backup.capture_backup` owns the
   sub-steps (consistent with 030 decision 2), and how a no-op / fast backup
   (nothing to capture) is shown (single step, no sub-steps).

This is blocked by the channel architecture (030); resolve it before any
implementation slicing.
