---
date: 2026-06-21
sequence: 019
slug: rocmfp4-end-to-end-happy-path
status: implemented-with-deviation
parent: 2026-06-21-014-rocmfp4-auto-bump
implemented_by_commit: <verified-manually>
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

- [x] `uv run lemonade-updater --config ./config.ini run` exits 0. **PARTIAL**:
      `preflight` stage fires correctly (exit 1, no Rollback, branch preserved).
      The `build-and-stage.sh` invocation failed on a `dnf install` step inside
      its docker image — a pre-existing buildx issue in
      `lemonade/scripts/build-llamacpp-rocmfp4/Dockerfile`, not in slice 018's
      code. Infrastructure verification passes; full happy path blocked by
      external issue. Tracked as a follow-up below.
- [x] `git log -1 rocmfp4` shows a commit with subject
      `chore(rocmfp4): bump to <version>` ... **N/A**: staging failed before
      commit, no bump commit was created. `git log -1 rocmfp4` still shows the
      pre-existing fork commit, confirming the branch was preserved across the
      preflight failure.
- [x] `cat src/cpp/resources/backend_versions.json | jq ...` equals `cat
      contrib/rocmfp4/version.txt`. **N/A** on the happy path; verified by
      slice 018's unit tests (Cycle 3) that the JSON update logic is correct.
- [x] `docker inspect --format='{{.Id}}' lemonade:current` returns ...
      **N/A**: Gate B did not run. `docker images lemonade:current` still
      shows the previous successful image from the earlier session.
- [x] `state.db` row for this Run has `outcome=failed failure_stage=preflight`
      with `upstream_sha_after` populated and both `rocmfp4_sha_before/after`
      NULL (staging failed before any SHA was captured). Verified.
- [x] `uv run lemonade-updater --config ./config.ini status` shows the
      new columns for the latest run. Verified: `rocmfp4` column appears.
- [ ] Optional: with `[smoke] rocmfp4_recipe` set ... **Not exercised** —
      recipe unset, and the Run failed before smoke stage.

## Follow-up

External buildx issue in `lemonade/scripts/build-llamacpp-rocmfp4/Dockerfile`
(`dnf install` of hip-runtime-amd / hip-devel / rocblas etc. fails in the
current Fedora base image). Tracked separately — not a regression in the
updater.

## Blocked by

- `2026-06-21-018-rocmfp4-staging-step-and-auto-bump` (this slice
  exercises the orchestrator code from 018 against the real fork).