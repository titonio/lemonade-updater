---
date: 2026-07-13
sequence: 032
slug: run-progress-conflict-substeps
status: open
wayfinder: grilling
parent: 2026-07-13-028-run-progress-status-wayfinder-map
blocked_by:
  - 2026-07-13-030-run-progress-channel-architecture
---

# Per-conflict / per-attempt sub-step progress

## Question

Decide how the `progress` sink (030) renders conflict-resolution progress,
given the gaps in research 029 (§3a): `resolve_conflict` emits only `path`
(no conflict index, no attempt number), the resolver loop is silent except
for `llm_transient_retry`, and per-tool-call ticks don't exist.

Resolve:

1. **Sub-step granularity.** What `progress.substep` / `update` calls the
   orchestrator and resolver emit: a "conflict N of M" line, a per-attempt
   "attempt k/15" tick, and whether the long LLM "thinking" loop gets a
   heartbeat (e.g. per tool call) or stays silent behind a spinner.

2. **Fields the resolver must surface.** What the resolver (`resolver/run.py`)
   needs to pass up so the sink can label attempts — conflict index, attempt
   number, conflicted file — and whether this requires changing
   `resolve_conflict` to carry `index`/`total` (today it carries only
   `path`).

3. **Attempt-budget visibility.** How the conflict-resolution budget (15
   tool calls / 2 gate retries per 029) is reflected in the live display, and
   whether Gate A repair retries (`conflict_repair_callback`) reuse the same
   sub-step rendering.

4. **Sink API shape.** Whether `progress` needs a dedicated
   `progress.conflict(path, index, total)` / `progress.attempt(n)` helper or
   composes from generic `substep`/`update`.

This is blocked by the channel architecture (030); resolve it before any
implementation slicing.
