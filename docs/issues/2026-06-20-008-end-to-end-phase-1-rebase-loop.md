---
date: 2026-06-20
sequence: 008
slug: end-to-end-phase-1-rebase-loop
status: implemented
commit: pending
parent: 2026-06-20-001-lemonade-updater-prd
---

# End-to-end Phase 1: rebase loop with LLM resolve + Gate A host build

## Parent

Parent PRD: `~/.hermes/plans/2026-06-20-001-lemonade-updater-prd.md` (lemonade-updater).

## What to build

Wire the slices 5/6/7 (rebase mechanics, backup primitives, LLM
resolver) into the `run` workflow, plus Gate A host build. This is
the first slice that delivers a full vertical through the agent — no
docker yet.

The `run` workflow becomes:

1. `fetch_upstream` (slice 6).
2. Compare to last-good upstream SHA in state.db. If unchanged, exit 0
   with `event=skipped` (already in slice 4).
3. `capture_backup` (slice 5).
4. `start_rebase` (slice 6). If UP_TO_DATE or FAST_FORWARD, skip to
   build. If CLEAN, skip resolve. If CONFLICT:
   - For each conflicted file, run `resolver.run` (slice 7).
   - Write the resolved file contents to disk.
   - `git add` the file, `git rebase --continue`.
   - If budget exhausted: `abort_rebase`, exit 1.
5. Gate A: `cmake --build --preset default web-app` on the host. If
   exit 0, log success. If non-zero:
   - Retry up to 2 times with the LLM given a fix-up prompt
     (re-invoke resolver with the build error in context).
   - If still failing: `abort_rebase`, exit 1.
6. Write the run row to state.db.
7. Exit 0.

New module: `src/lemonade_updater/build.py`:

- `host_build(repo_path: Path) -> BuildResult` — runs the cmake build
  command, captures stdout/stderr, returns a `BuildResult` Pydantic
  model with exit code, duration, and last 50 lines of stderr.

`run` is now a single orchestrator function in `cli.py` (or split into
`workflow.py` for testability). The orchestrator's job is plumbing
between the primitives.

Tests:

- `tests/cli/test_phase_1.py::test_clean_rebase_exits_0` — fixture
  with no conflicts, mocked LLM, asserts exit 0 + state.db row
  recorded.
- `tests/cli/test_phase_1.py::test_resolved_conflict_exits_0` —
  fixture with 1 textual-overlap conflict, mocked LLM that returns a
  valid resolution, asserts exit 0 + rebase completed.
- `tests/cli/test_phase_1.py::test_budget_exhausted_aborts_rebase` —
  fixture with 1 conflict, mocked LLM that always errors, asserts
  `git rebase --abort` was called and exit 1.
- `tests/cli/test_phase_1.py::test_gate_a_failure_aborts_rebase` —
  fixture with resolved conflict but broken build, asserts exit 1.

A completed slice is demoable by:
1. Running `lemonade-updater run` against the test fixture with a
   planted textual-overlap conflict.
2. Watching the JSON-lines log stream the full pipeline.
3. Seeing `lemonade-updater status` show the successful run.

## Acceptance criteria

- [ ] `lemonade-updater run` against a no-conflict fixture exits 0 and
      writes a successful state.db row.
- [ ] `lemonade-updater run` against a planted-conflict fixture (with
      a mocked LLM returning a valid resolution) exits 0 and writes a
      successful state.db row.
- [ ] `lemonade-updater run` against a fixture where the LLM exceeds
      budget exits 1, calls `git rebase --abort`, and writes a
      `failed` row with `failure_stage=resolve`.
- [ ] `lemonade-updater run` against a fixture where Gate A fails
      after 2 retries exits 1 and writes a `failed` row with
      `failure_stage=gate_a`.
- [ ] JSON-lines log includes every step (`fetch_upstream`,
      `capture_backup`, `start_rebase`, `resolve_conflict`,
      `host_build`, `record_run`).
- [ ] All Phase-1 CLI-seam tests pass.

## Blocked by

- `2026-06-20-004-no-op-happy-path`
- `2026-06-20-005-backup-and-rollback-primitives`
- `2026-06-20-006-conflict-detection-and-rebase-orchestration`
- `2026-06-20-007-llm-resolver`