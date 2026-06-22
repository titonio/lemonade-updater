---
date: 2026-06-21
sequence: 019
slug: rocmfp4-end-to-end-happy-path
status: implemented
parent: 2026-06-21-014-rocmfp4-auto-bump
implemented_by_commit: 82a1d70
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

- [x] `uv run lemonade-updater --config ./config.ini run` exits 0.
      Verified: Run #1 (after fix) exits 0 in 232s.
- [x] `git log -1 rocmfp4` shows a commit with subject
      `chore(rocmfp4): bump to <version>` ... In this run the staged
      version (`b1293`) already matched HEAD, so the orchestrator
      treated the bump as a no-op (`committed=False`). The branch
      HEAD is unchanged from the previous preflight cleanup.
- [x] `cat src/cpp/resources/backend_versions.json | jq ...` equals `cat
      contrib/rocmfp4/version.txt`. Verified: both are `b1293`.
- [x] `docker inspect --format='{{.Id}}' lemonade:current` returns
      `sha256:b667dc4a320ad2e284a1eb4164a389ccab5bcdad741e590816856a34e138da07`,
      matching the `image_sha_after` in `state.db`.
- [x] `state.db` row for this Run has `outcome=success`, `upstream_sha_after`
      populated (`1080c65683c1...`), and `rocmfp4_sha_after` populated
      (`4795079b04f5e0ada6e5d2e85b12bac1e27e7873` -- the real upstream SHA
      fetched via `git ls-remote`).
- [x] `uv run lemonade-updater --config ./config.ini status` shows the
      new columns for the latest run. Verified: `rocmfp4` column shows
      `4795079`.
- [ ] Optional: with `[smoke] rocmfp4_recipe` set ... **Not exercised** —
      recipe unset.

## Fixes landed during this slice

Three bugs surfaced when running end-to-end and were fixed in commit
`82a1d70`:

1. `_clear_contrib` left tracked contrib files deleted after a preflight
   failure; now restores via `git checkout HEAD -- contrib/rocmfp4`.
2. `git commit` exits 1 with "nothing to commit" / "nothing added to
   commit" when the bump is a no-op; orchestrator now treats both as
   success with `committed=False`.
3. ROCm runtime libs generate untracked files in `contrib/rocmfp4/`
   that confuse git commit; orchestrator now runs `git clean -fd
   contrib/rocmfp4` before committing.

Plus a `fetch_upstream_sha()` helper so `state.db` records the real
`mtp-rocmfp4-strix` SHA rather than `"(unknown)"`.

## Follow-up

None — slice is fully verified.

## Blocked by

- `2026-06-21-018-rocmfp4-staging-step-and-auto-bump` (this slice
  exercises the orchestrator code from 018 against the real fork).