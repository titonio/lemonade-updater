---
date: 2026-06-20
sequence: 012
slug: phase-3-production-swap-and-polish
status: implemented
parent: 2026-06-20-001-lemonade-updater-prd
commit: bd70e3b
---

# Phase 3: production custom branch swap + observability polish

## Parent

Parent PRD: `~/.hermes/plans/2026-06-20-001-lemonade-updater-prd.md` (lemonade-updater).

## What to build

The PRD-deferred Phase 3 work: swap the test fixture's fake branch for
the operator's real custom branch, validate the same loop against
production-shape diffs, and add observability polish. This slice is
mostly operator-facing UX rather than new code paths.

- Add a `production` profile mode (e.g. via `config.ini` key
  `mode=production|fixture`) that:
  - Reads the production fork path from `lemonade.repo.path`.
  - Reads the production compose file path from `compose.file`.
  - Loads the production `smoke-tests.yaml` (default: `/live` + a real
    `/v1/chat/completions` call with a tiny prompt).
- Validate the production smoke-test defaults against a real-deployed
  lemonade: pick a real prompt + timeout that reliably returns 200
  within 10s on a freshly-deployed container with a small model
  pre-loaded.
- Add an **operator-facing summary line** at the top of every run log:
  a single human-readable line summarising the run's outcome
  ("2026-06-20 09:00:00 run_id=42 outcome=success upstream=abc1234
  image=def5678 duration=3m12s") so the operator can grep a directory
  of logs without parsing JSON-lines. The full JSON-lines log follows
  below the summary line.
- Add a `lemonade-updater log` subcommand that prints the summary
  lines of the last N runs (default 10), so the operator can
  spot-check without opening files.
- Add a run-history query: `lemonade-updater history --limit 30` that
  prints a tabular view of runs from state.db with filters
  (`--outcome=failed`, `--since=YYYY-MM-DD`).
- Resolve the deferred "auto-revert surface to operator" PRD question
  with the operator-facing summary line + the `log` subcommand.
- Document the production cutover in the project README: how to clone
  the production fork, how to point `config.ini` at it, how to do a
  one-off dry-run before enabling the cron.

A completed slice is demoable by:
1. Pointing `config.ini` at the production fork and running
   `lemonade-updater dry-run`. Observing `would_rebase=true/false`
   without any state changes.
2. Running `lemonade-updater run` once. Observing the new summary
   line at the top of the log, and `lemonade-updater status` showing
   the run.
3. Running `lemonade-updater log --limit 5` and seeing the
   human-readable summary lines.

## Acceptance criteria

- [ ] `config.ini` supports a `mode` key switching between `fixture`
      and `production` profiles.
- [ ] Production smoke-tests.yaml exists and validates against a
      real-deployed lemonade (return 200 within 10s).
- [ ] Every JSON-lines log file has a single human-readable summary
      line at the top, before the JSON events.
- [ ] `lemonade-updater log [--limit N]` prints recent summary lines.
- [ ] `lemonade-updater history [--limit N] [--outcome ...] [--since ...]`
      prints a tabular view of runs from state.db.
- [ ] Project README has a "production cutover" section.
- [ ] All Phase-3 unit + CLI-seam tests pass.

## Blocked by

- `2026-06-20-011-end-to-end-phase-2-full-pipeline`