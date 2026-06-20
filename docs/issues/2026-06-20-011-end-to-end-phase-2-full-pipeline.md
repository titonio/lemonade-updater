---
date: 2026-06-20
sequence: 011
slug: end-to-end-phase-2-full-pipeline
status: implemented
parent: 2026-06-20-001-lemonade-updater-prd
implemented_by_commit: PENDING
---

# End-to-end Phase 2: full pipeline integration + state.db observability

## Parent

Parent PRD: `~/.hermes/plans/2026-06-20-001-lemonade-updater-prd.md` (lemonade-updater).

## What to build

The full vertical through the agent. After this slice,
`lemonade-updater run` exercises every layer end-to-end against the
test fixture: fetch, backup, rebase, LLM resolve, host build, docker
build, image tag, compose up, smoke tests, state.db row, exit code.

This slice is mostly integration polish and end-to-end test coverage —
the heavy lifting landed in slices 8/9/10. Specifically:

- Verify the orchestrator in `workflow.py` (or `cli.py`) chains every
  step correctly, with consistent logging at each step and consistent
  state.db writes.
- Add a CLI-seam test suite that exercises the failure-mode table from
  the PRD end-to-end:
  - Upstream unchanged → exit 0, `event=skipped`.
  - Upstream moved, no conflicts → exit 0, fast-forward deploy.
  - Upstream moved, conflicts resolved by LLM → exit 0, full deploy.
  - LLM budget exhausted → exit 1, rebase aborted, state.db row with
    `failure_stage=resolve`.
  - Gate A failed after 2 retries → exit 1, rebase aborted, state.db
    row with `failure_stage=gate_a`.
  - Gate B (docker build) failed → exit 1, no deploy, state.db row with
    `failure_stage=gate_b`.
  - Gate C (smoke) failed → exit 1, rollback, state.db row with
    `failure_stage=gate_c`.
  - Rollback itself failed → exit 2 (after one 30s backoff retry).
- Ensure `lemonade-updater status` reads from state.db and renders the
  full recent-runs table.
- Update the project README with an "end-to-end demo" section showing
  how to run the full pipeline against the test fixture.
- Verify pre-commit hooks pass on every committed file.

A completed slice is demoable by:
1. Running `uv run pytest tests/cli/ -v` and seeing all
   end-to-end failure-mode tests pass.
2. Running `uv run lemonade-updater run` against the fixture on a
   docker-enabled host with the LLM mocked to return valid resolutions.
3. Running `uv run lemonade-updater status` and seeing the full run
   history.

## Acceptance criteria

- [ ] All 8 failure-mode tests in the PRD's failure-mode table pass
      through the CLI seam.
- [ ] `lemonade-updater status` renders recent runs with date, outcome,
      failure_stage, upstream SHA, image SHA.
- [ ] `lemonade-updater run` exits 0 on the no-conflict fixture on a
      docker-enabled host.
- [ ] Project README has an "end-to-end demo" section.
- [ ] Pre-commit hooks pass on every committed file.
- [ ] CI-equivalent test command (`uv run pytest -m "not docker"`)
      passes on a host without docker.

## Blocked by

- `2026-06-20-010-smoke-tests-and-compose-deploy`