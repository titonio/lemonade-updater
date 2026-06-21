---
date: 2026-06-21
sequence: 016
slug: preflight-failure-stage-and-state-db-rocmfp4-columns
status: implemented
implemented_by_commit: c8d45e93282c11f77edf3c049fddfc29805e08e3
parent: 2026-06-21-014-rocmfp4-auto-bump
---

# `preflight` failure stage + state.db rocmfp4 columns

## Parent

Parent PRD: `docs/prd/2026-06-21-014-rocmfp4-auto-bump.md`.

## What to build

Extend the `runs` table with two nullable columns for the rocmfp4
upstream SHA before/after each Run, and add a new `FAILURE_STAGE_PREFLIGHT`
constant to the failure-stage enum. The `status` and `history` commands
display the new columns (truncated to 7 chars, matching `upstream_sha_after`).
A backward-compatible migration handles existing rows (NULL in both
columns). The `preflight` stage is recorded when the ROCmFP4 staging step
fails; no Rollback is triggered (the rebased branch is preserved).

## Acceptance criteria

- [ ] `runs` table has `rocmfp4_sha_before TEXT NULL` and
      `rocmfp4_sha_after TEXT NULL` columns.
- [ ] Schema migration is additive; pre-existing rows from before this
      slice read with NULL in both columns.
- [ ] `FAILURE_STAGE_PREFLIGHT` constant exists in the failure-stage
      enum and is plumbed through `record_run`.
- [ ] `status` and `history` commands display the new columns, truncated
      to 7 chars.
- [ ] A synthetic Run with `outcome=failed stage=preflight` records
      `rocmfp4_sha_before` populated and `rocmfp4_sha_after` NULL
      (staging failed before commit).
- [ ] A successful Run records both columns populated.
- [ ] `uv run ruff check src/ tests/` exits 0.
- [ ] `uv run pyright src/` exits 0.
- [ ] `uv run pytest tests/ -q` shows all prior tests passing plus new
      tests for the migration + display.

## Blocked by

- `2026-06-21-015-rocmfp4-glossary-and-adrs` (verifies the vocabulary
  this slice's tests will reference).