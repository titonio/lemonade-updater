---
date: 2026-06-21
sequence: 019
slug: rocmfp4-end-to-end-happy-path
status: proposed
parent: 2026-06-21-014-rocmfp4-auto-bump
---

# End-to-end ROCmFP4 happy path against the real fork

## Parent

Parent PRD: `docs/prd/2026-06-21-014-rocmfp4-auto-bump.md`.

## What to build

Verify slice 018 against the real fork at `/home/rute/ai/projgit/lemonade`.
Run `uv run lemonade-updater --config ./config.ini run` end-to-end.
Confirm the bump commit lands on the `rocmfp4` branch, `backend_versions.json`
`llamacpp-rocmfp4.rocm` is updated, the staged `contrib/rocmfp4/version.txt`
matches the Dockerfile's install-time check, Gate A passes (cmake --build),
Gate B passes (docker build + `lemond --help`), and `lemonade:current` is
re-tagged to the new image SHA. The Run row in `state.db` carries both
`upstream_sha_after` and `rocmfp4_sha_after` populated.

This is a HITL slice because it requires a real docker daemon, ~2 minutes
of buildx time, and a human eyeballing the resulting bump commit and
image tag.

## Acceptance criteria

- [ ] `uv run lemonade-updater --config ./config.ini run` exits 0.
- [ ] `git log -1 rocmfp4` shows a commit with subject
      `chore(rocmfp4): bump to <version>` and body containing the
      rocmfp4 upstream SHA.
- [ ] `cat src/cpp/resources/backend_versions.json | jq .["llamacpp-rocmfp4"].rocm`
      equals the contents of `cat contrib/rocmfp4/version.txt`.
- [ ] `docker inspect --format='{{.Id}}' lemonade:current` returns a
      non-empty image ID matching the SHA recorded in `state.db`.
- [ ] `state.db` row for this Run has `outcome=success`, both
      `upstream_sha_after` and `rocmfp4_sha_after` populated.
- [ ] `uv run lemonade-updater --config ./config.ini status` shows the
      new columns for the latest run.
- [ ] Optional: with `[smoke] rocmfp4_recipe` set in `config.ini`, the
      rocmfp4 smoke runs and passes when `rocmfp4_sha_after !=
      rocmfp4_sha_before`.

## Blocked by

- `2026-06-21-018-rocmfp4-staging-step-and-auto-bump` (this slice
  exercises the orchestrator code from 018 against the real fork).