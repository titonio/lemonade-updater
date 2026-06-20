---
date: 2026-06-20
sequence: 004
slug: no-op-happy-path
status: drafted
parent: 2026-06-20-001-lemonade-updater-prd
---

# No-op happy path: CLI subcommands with upstream-unchanged short-circuit

## Parent

Parent PRD: `~/.hermes/plans/2026-06-20-001-lemonade-updater-prd.md` (lemonade-updater).

## What to build

Wire up the three top-level CLI subcommands (`run`, `status`, `dry-run`)
and prove the end-to-end happy path where upstream `main` has not moved
since the last successful run.

- `cli.py` dispatches to three subcommands:
  - `lemonade-updater run` — full workflow. On this slice, the workflow
    is: fetch upstream, compare to last successful upstream SHA in
    `state.db`, exit 0 if unchanged (logging
    `event=skipped reason=upstream_unchanged`).
  - `lemonade-updater status` — read state.db, print the last 5 runs as
    a human-readable table (date, outcome, failure_stage if any,
    upstream SHA, image SHA).
  - `lemonade-updater dry-run` — same as `run` but stops after the
    upstream-unchanged short-circuit, plus a `--verbose` flag that
    prints what *would* happen on a real run (rebase targets, build
    commands, etc.) without executing them.
- `git_ops.py` gains a `fetch_upstream(path)` helper that runs
  `git fetch origin main` and returns the new upstream SHA. For this
  slice, fetch is wired but no rebase/build/deploy happens yet — those
  are in slice 7+.

A completed slice is demoable by:
1. Running `uv run lemonade-updater run` once — produces
   `event=executed (or skipped if upstream unchanged)`, exits 0,
   writes a row to `state.db`.
2. Running it again immediately — exits 0, logs
   `event=skipped reason=upstream_unchanged`.
3. Running `uv run lemonade-updater status` — shows the previous run.

## Acceptance criteria

- [ ] `uv run lemonade-updater run` works end-to-end against the test
      fixture from slice 003, exits 0, writes a `runs` row in state.db.
- [ ] Running `run` twice without upstream changes produces
      `event=skipped reason=upstream_unchanged` on the second call.
- [ ] `uv run lemonade-updater status` prints a readable table of recent
      runs.
- [ ] `uv run lemonade-updater dry-run` exits 0 and logs
      `event=dry_run` without making any state changes.
- [ ] CLI-seam test: `tests/cli/test_no_op_run.py::test_unchanged_upstream_exits_0`
      passes.
- [ ] CLI-seam test: `tests/cli/test_no_op_run.py::test_status_prints_recent_runs`
      passes.

## Blocked by

- `2026-06-20-002-project-bootstrap-and-cli-infra`
- `2026-06-20-003-test-fixture-make-fixture-script`