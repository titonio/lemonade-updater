---
date: 2026-07-13
sequence: 028
slug: run-progress-status-wayfinder-map
status: open
wayfinder: map
---

# Live progress & status display for `run` — wayfinder map

## Destination

A fully-specified design (PRD/ADR-ready) for a **live progress & status
display** on `lemonade-updater run`, ready for the implement skill to slice
into implementation tickets. The display:

- is for the **interactive operator** (stdout JSON-lines untouched; human
  progress goes to **stderr**);
- is a **`rich`-based step list** (~7 pipeline stages + key sub-steps) with a
  spinner + elapsed time on the active step;
- captures long build subprocess output (`cmake`, `docker`) **live to the run
  log file** while showing a spinner, and tails it on failure;
- is **always on**, with a plain-line fallback when stderr is not a TTY;
- covers the **`run` (full workflow)** command only.

The map is done when nothing remains to **decide** before someone builds it.

## Notes

- **Domain**: lemonade-updater `run` orchestration (`cli._do_run` →
  `workflow.run_workflow`). Consult `CONTEXT.md`, `cli.py`, `workflow.py`,
  `log.py`, and `build.py`/`deploy.py`/`smoke.py`/`backup.py`/`rocmfp4.py`.
- **Skills every session should consult**: `/grilling` + `/domain-modeling`.
  This is a decision map, not a build plan. Update `CONTEXT.md`/ADRs inline as
  decisions crystallize; offer ADRs sparingly.
- **Repo conventions**: issues are files in `docs/issues/`
  (`YYYY-MM-DD-NNN-slug.md`, frontmatter `date`/`sequence`/`slug`/`status`/
  `parent`/`blocked_by`/`wayfinder`); PRDs in `docs/prd/`. Wayfinder tickets
  add a `wayfinder: <type>` field and a `## Question` body — decision
  artifacts, NOT implementation slices. Quality gates: `uv run ruff check
  --fix src/ tests/`, `uv run ruff format src/ tests/`, `uv run pyright src/`,
  `uv run pytest -v`.
- **Standing preferences (settled during destination-naming)**:
  - Audience = interactive operator; JSON-lines on stdout preserved; human
    progress on stderr.
  - Visual = `rich` step list + spinner + elapsed; long builds captured to the
    run log file, tail-on-failure.
  - Granularity = pipeline stages + per-conflict (file, attempt N/15) and
    backup-capture sub-steps.
  - Scope = `run` (full workflow) only. Always on; plain-line fallback when
    stderr is not a TTY.
  - Dependency = add `rich`.
- **Critical architectural fact**: `workflow._RunLogCapture` (workflow.py:151)
  replaces module-level `log.emit` with a buffer flushed to stdout + the run
  log file only in `__exit__`. So `log.emit` events are **not** streamed live
  during the run; live progress must come from a **separate** stderr channel,
  not the structured log.

## Decisions so far

- [Run progress: event inventory](docs/research/2026-07-13-029-run-progress-event-inventory.md) — every run-pipeline `log.emit`, the 8-stage model, streaming/capture gaps, and where live subprocess capture must be added.
- [Progress-channel architecture](docs/issues/2026-07-13-030-run-progress-channel-architecture.md) — separate `progress` stderr sink (Option A); orchestrator-owned stages + leaf-owned sub-steps via singleton; stderr-only rich console; context-managed lifecycle in `cli.run` covering success/failure/`KeyboardInterrupt`.

## Not yet specified

- **Reusable progress API for future subcommands.** Whether the chosen
  `progress` sink is designed as a reusable module other subcommands could
  adopt later (e.g. `dry-run`). Held until `run` is settled.
- **Auto-bump step visibility.** The ROCmFP4 auto-bump commit
  (`chore(rocmfp4): bump to <version>`) — whether it gets its own sub-step or
  folds into the staging step. Minor; revisit after the staging instrumentation
  exists.

## Out of scope

- **`dry-run` / other subcommands.** The user scoped this effort to `run`
  (full workflow) only. `dry-run`, `status`, `log`, `history` are excluded;
  they may adopt the API later as a fresh effort, not a resumption.
- **Replacing or changing the JSON-lines format.** stdout stays the buffered
  structured log (consumed by `log`/`history` and greppable run logs). The
  progress display is additive on stderr; the structured event vocabulary is
  out of scope to change.
- **Machine-parseable progress for cron.** Interactive operator is the
  priority; the JSON-lines stream already serves machine consumers. A
  structured progress stream for automation is out of scope here.
