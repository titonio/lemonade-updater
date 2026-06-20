---
date: 2026-06-20
sequence: 006
slug: conflict-detection-and-rebase-orchestration
status: implemented
parent: 2026-06-20-001-lemonade-updater-prd
commit: 80c266a
---

# Conflict detection + rebase orchestration

## Parent

Parent PRD: `~/.hermes/plans/2026-06-20-001-lemonade-updater-prd.md` (lemonade-updater).

## What to build

The git mechanics layer: fetch, detect "upstream moved," start rebase,
detect conflicts, abort on conflict. No LLM involvement on this slice —
conflicts just abort the rebase with a clear error. The LLM resolver
plugs in at slice 7.

- Extend `git_ops.py` with:
  - `fetch_upstream(repo_path: Path) -> str` — `git fetch origin main`,
    return the new upstream SHA.
  - `start_rebase(repo_path: Path, upstream_sha: str)` — `git rebase
    <upstream_sha>` against the fork's current branch. Returns a
    `RebaseOutcome` enum: `FAST_FORWARD | CLEAN | CONFLICT |
    UP_TO_DATE`.
  - `abort_rebase(repo_path: Path)` — `git rebase --abort`. Idempotent
    — safe to call even if no rebase is in progress (must not error).
  - `conflicted_files(repo_path: Path) -> list[Path]` — list of files
    with `<<<<<<<` markers (or `git diff --name-only --diff-filter=U`).
  - `current_head(repo_path: Path) -> str` — `git rev-parse HEAD`.
- The CLI's `dry-run` subcommand now goes further: it runs
  `fetch_upstream`, compares to last-good, and reports what *would*
  happen (`would_rebase=true/false`, `would_conflict=true/false` based
  on a non-destructive `git rebase --merge --no-commit` test). For this
  slice, `dry-run` does NOT modify state.
- `git_ops` errors are mapped to typed exceptions in `errors.py`
  (`GitError`, `RebaseConflict`).

A completed slice is demoable by:
1. Running `lemonade-updater dry-run` against the test fixture
   (with planted conflicts).
2. Observing `would_rebase=true would_conflict=true` in the dry-run
   output, with `exit_code=0` (dry-run is read-only).

## Acceptance criteria

- [ ] `git_ops.start_rebase` correctly distinguishes the four outcomes
      (FAST_FORWARD, CLEAN, CONFLICT, UP_TO_DATE).
- [ ] `git_ops.abort_rebase` is idempotent — calling it when no rebase
      is in progress does not raise.
- [ ] `git_ops.conflicted_files` lists exactly the conflicted paths.
- [ ] `lemonade-updater dry-run` against the planted-conflict fixture
      reports `would_rebase=true would_conflict=true` without modifying
      state.
- [ ] CLI-seam test: `tests/cli/test_dry_run.py::test_dry_run_reports_would_conflict`
      passes.
- [ ] Unit test: `tests/git_ops/test_rebase_outcomes.py` covers all four
      outcomes against a temp git repo.

## Blocked by

- `2026-06-20-002-project-bootstrap-and-cli-infra`
- `2026-06-20-003-test-fixture-make-fixture-script`