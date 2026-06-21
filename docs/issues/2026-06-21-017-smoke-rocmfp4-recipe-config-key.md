---
date: 2026-06-21
sequence: 017
slug: smoke-rocmfp4-recipe-config-key
status: implemented
parent: 2026-06-21-014-rocmfp4-auto-bump
implemented_by_commit: 347d9a0
---

# `[smoke] rocmfp4_recipe` config key + smoke runner wiring

## Parent

Parent PRD: `docs/prd/2026-06-21-014-rocmfp4-auto-bump.md`.

## What to build

Extend `config.ini` parsing to read a new `[smoke] rocmfp4_recipe = <name>`
key, off by default. When set, the smoke runner executes a rocmfp4-specific
smoke test (a `POST /v1/chat/completions` against the named recipe) after
the default smoke, **only when** `rocmfp4_sha_after != rocmfp4_sha_before`
this Run. Failure treats as Gate C failure (Rollback, exit 1). The
`dry-run --verbose` output includes the planned rocmfp4 smoke (or its
absence).

## Acceptance criteria

- [ ] `config.ini.example` documents the new `[smoke] rocmfp4_recipe`
      key with default empty.
- [ ] `Config` (or a new `SmokeConfig` sub-model) parses the key as
      `str | None` with `None` when absent or empty.
- [ ] Smoke runner gains a conditional branch: when
      `rocmfp4_recipe is not None AND rocmfp4_sha_after != rocmfp4_sha_before`,
      execute the rocmfp4 smoke after the default smoke.
- [ ] Unit tests cover: (a) `rocmfp4_recipe` unset → no rocmfp4 smoke,
      (b) `rocmfp4_recipe` set + SHA unchanged → no rocmfp4 smoke,
      (c) `rocmfp4_recipe` set + SHA changed → rocmfp4 smoke runs and
      is asserted in order (after default smoke).
- [ ] `dry-run --verbose` JSON-lines output includes `rocmfp4_smoke:
      planned|skipped` with reason.
- [ ] `uv run ruff check src/ tests/` exits 0.
- [ ] `uv run pyright src/` exits 0.
- [ ] `uv run pytest tests/ -q` shows all prior tests passing plus new
      tests for the three cases above plus the dry-run output.

## Blocked by

- `2026-06-21-016-preflight-failure-stage-and-state-db-rocmfp4-columns`
  (depends on the `rocmfp4_sha_after` column being queryable from the
  smoke runner).