---
date: 2026-07-13
sequence: 029
slug: run-progress-event-inventory
status: closed
wayfinder: research
parent: 2026-07-13-028-run-progress-status-wayfinder-map
assignee: lemonade-updater
blocked_by: []
---

# Inventory of `log.emit` sites & canonical stage/substep taxonomy

## Question

Enumerate every `log.emit` call across the `run` pipeline and derive the
canonical progress model the live display will render. This ticket is the
fact base that the architecture (030) and sub-step tickets (031–034) build on,
so it must be resolved first.

Resolve:

1. **Event census.** List every `log.emit(event, ...)` call site in
   `cli.py`, `workflow.py`, `git_ops.py`, `build.py`, `deploy.py`,
   `smoke.py`, `backup.py`, and `rocmfp4.py` that fires during a `run`. For
   each: file:line, event name, level, and the fields it carries (especially
   any `stage` value). Note which already imply a progress step boundary
   (e.g. `rebase_started`, gate results, `rollback_*`) versus pure outcomes.

2. **Canonical stage list.** Propose the ~7 top-level pipeline stages a
   `run` passes through (Backup → Fetch upstream → Rebase (+ conflict
   resolution) → Gate A host build → Gate B image build → Gate C deploy +
   smoke → done/rolled-back), grounded in the actual call order in
   `workflow.run_workflow`. Flag where the code does NOT currently emit a
   boundary event for a stage the operator would expect to see.

3. **Sub-step gaps.** Identify where per-conflict / per-attempt and
   backup-capture progress would need *new* signals not emitted today (e.g.
   the resolver loop in `resolver/run.py` — what does it emit at
   resolver/run.py ~174, and is the conflicted file + attempt number exposed?).

4. **Long subprocess boundaries.** Mark which stages shell out to `cmake` /
   `docker` / `docker compose` (the ones needing live capture + spinner per
   031), and whether those callsites are already centralised or scattered.

Deliver as a Markdown findings file in `docs/research/` (link it from the
resolution comment). No code — this is an AFK research ticket resolved by a
`/research` subagent; the charting session fires that subagent.

## Resolution

Findings: [docs/research/2026-07-13-029-run-progress-event-inventory.md]
(branch `research/run-progress-event-inventory`).

- **Events are buffered, not streamed.** `_RunLogCapture` (workflow.py:130)
  replaces the `log.emit` module attribute and flushes only at run end, so a
  live display cannot consume these events in real time. Exception:
  `rocmfp4.py` does `from lemonade_updater.log import emit` (direct import),
  so its preflight events *bypass* the buffer and stream live — out of order
  vs the rest. Confirms ticket 030 must use a **separate** stderr channel.
- **Only 4 modules emit during a run:** `workflow.py` (~30 events),
  `rocmfp4.py` (5), `resolver/run.py` (1: `llm_transient_retry`), plus
  `cli.py` (out-of-body). Leaf modules `git_ops`/`build`/`deploy`/`smoke`/
  `backup`/`images` emit **nothing** — they are the natural call sites for new
  progress signals.
- **Canonical 8 stages** (Fetch → Backup → Rebase + resolve → ROCmFP4
  preflight → Gate A → Gate B → Gate C → Done/Rolled-back), grounded in
  `_run_workflow_body` order. Missing boundary events: rebase-complete,
  gate-start markers, rocmfp4-staging-start, rollback-start, backup progress.
- **Sub-step gaps:** `resolve_conflict` emits only `path` — no conflict index,
  no attempt number; the logical attempt index is never emitted as a
  standalone signal, and individual LLM tool calls are silent. Backup capture
  has no progress events.
- **Subprocesses centralised** in 5 runners (`build._run_subprocess`,
  `images._run_docker`, `deploy._run_compose`, `git_ops`/`backup._run_git`,
  `rocmfp4._run`) — easy to wrap for live capture + spinner, but each only
  emits post-hoc.
