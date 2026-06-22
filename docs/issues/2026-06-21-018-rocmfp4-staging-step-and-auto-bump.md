---
date: 2026-06-21
sequence: 018
slug: rocmfp4-staging-step-and-auto-bump
status: implemented
implemented_by_commit: f087d48b546fa12216c5761c80f3f4c42cdb0a65
parent: 2026-06-21-014-rocmfp4-auto-bump
---

# ROCmFP4 staging step + Auto-bump commit + resolver prompt addition

## Parent

Parent PRD: `docs/prd/2026-06-21-014-rocmfp4-auto-bump.md`.

## What to build

Insert a new **ROCmFP4 staging** step in the orchestrator between LLM
conflict resolution and Gate A. The step invokes
`scripts/build-llamacpp-rocmfp4/build-and-stage.sh` (without
`--use-local`), reads the resulting `contrib/rocmfp4/version.txt`, writes
the new value into `src/cpp/resources/backend_versions.json`
`llamacpp-rocmfp4.rocm`, and authors a `chore(rocmfp4): bump to <version>`
commit on the fork (agent identity
`"lemonade-updater <lemonade-updater@localhost>"`, body includes the
rocmfp4 upstream SHA). On failure: clear `contrib/rocmfp4/*`, record
`outcome=failed stage=preflight`, exit 1, **no Rollback**. The resolver's
system prompt gets a targeted addition for `backend_versions.json` and
`contrib/rocmfp4/`.

## Acceptance criteria

- [ ] Orchestrator invokes `build-and-stage.sh` between conflict
      resolution and Gate A. Verified by mocked-subprocess test that
      asserts call order: rebase → resolve → rocmfp4_stage → host_build →
      docker_build.
- [ ] On successful staging, `backend_versions.json` is updated with the
      new version string read from `contrib/rocmfp4/version.txt` and a
      commit with message `chore(rocmfp4): bump to <version>` is
      authored on the fork's branch head.
- [ ] The commit body includes the rocmfp4 upstream SHA (the HEAD of
      `mtp-rocmfp4-strix` at staging time).
- [ ] On preflight failure: `contrib/rocmfp4/*` is removed, the
      `runs` row is recorded with `outcome=failed` and
      `failure_stage='preflight'`, exit code 1, **no Rollback** is
      invoked (verified by mocked `restore_backup` not called).
- [ ] The rebased branch state is preserved on preflight failure
      (verified: LLM-resolved conflict-resolution commits remain on the
      branch; the next Run sees UP_TO_DATE on the rebase).
- [ ] Resolver `_SYSTEM_PROMPT` contains the targeted addition for
      `backend_versions.json` and `contrib/rocmfp4/` paths. Snapshot test
      pins the addition text.
- [ ] Existing Gate A/B/C failure paths still fire Rollback as today
      (regression: mocked `restore_backup` is called on Gate A failure).
- [ ] `uv run ruff check src/ tests/` exits 0.
- [ ] `uv run pyright src/` exits 0.
- [ ] `uv run pytest tests/ -q` shows all prior tests passing plus new
      tests for: call order, bump commit format, preflight failure
      cleanup, preflight failure no-Rollback, snapshot prompt.

## Blocked by

- `2026-06-21-017-smoke-rocmfp4-recipe-config-key` (depends on the smoke
  runner reading `rocmfp4_sha_after` to decide whether to fire the
  rocmfp4 smoke, which is downstream of this slice's bump commit).