---
date: 2026-06-21
sequence: 015
slug: rocmfp4-glossary-and-adrs
status: implemented
parent: 2026-06-21-014-rocmfp4-auto-bump
implemented_by_commit: cb1f85a
---

# Glossary + ADR docs for ROCmFP4 pipeline

## Parent

Parent PRD: `docs/prd/2026-06-21-014-rocmfp4-auto-bump.md`.

## What to build

Verify that the ROCmFP4 pipeline has canonical vocabulary in `CONTEXT.md`
and that the load-bearing design decisions are recorded as ADRs. The
glossary section `## ROCmFP4 pipeline` defines **ROCmFP4 staging**,
**ROCmFP4 upstream**, and **Auto-bump**, distinct from the existing
**Upstream** term (which refers to lemonade-sdk/lemonade). ADR `0005`
records the orchestrator's commit-authoring behavior; ADR `0006` records
the always-fresh deployment posture.

## Acceptance criteria

- [ ] `CONTEXT.md` contains a `## ROCmFP4 pipeline` section with three
      glossary entries: **ROCmFP4 staging**, **ROCmFP4 upstream**, **Auto-bump**.
- [ ] `docs/adr/0005-auto-bump-rocmfp4-backend-every-run.md` exists and
      records the orchestrator-authors-commit decision with considered
      alternatives.
- [ ] `docs/adr/0006-always-fresh-rocmfp4-backend.md` exists and records
      the always-fresh deployment posture with the safety-model analysis.
- [ ] Existing ADRs `0001` through `0004` are unchanged.
- [ ] `uv run ruff check src/ tests/` exits 0.
- [ ] `uv run pyright src/` exits 0.
- [ ] `uv run pytest tests/ -q` shows all prior tests passing (no
      behavioral change to the orchestrator — this slice is docs-only).

## Blocked by

None - can start immediately.