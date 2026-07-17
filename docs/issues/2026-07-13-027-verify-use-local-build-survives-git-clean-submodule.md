---
date: 2026-07-13
sequence: 027
slug: verify-use-local-build-survives-git-clean-submodule
status: open
wayfinder: task
parent: 2026-07-13-020-rocmfp4-local-clone-wayfinder-map
assignee:
blocked_by: []
---

# Verify --use-local build survives the git clean / git submodule lines

## Question

Surfaced by the *install_from_github consistency check* research (ticket 026,
findings at `docs/research/2026-07-13-install-from-github-consistency-check.md`):
`scripts/build-llamacpp-rocmfp4/build-and-stage.sh`'s `--use-local` patch
(`build-and-stage.sh:118-130`) replaces only `Dockerfile:53`
(`RUN git clone -b ${BRANCH} --single-branch --recursive ${REPO} .`) with
`COPY rocmfp4-src/ /opt/llama.cpp/`. The `rsync` at `build-and-stage.sh:111`
excludes `.git`, so the COPY'd tree has no `.git` directory. But
`scripts/build-llamacpp-rocmfp4/Dockerfile:58-59` still runs
`git clean -xdf && git submodule update --recursive && ...` — which would
`fatal: not a git repository` and (under `set -euo pipefail` + the `&&` chain)
abort the RUN, failing the `docker buildx build` during ROCmFP4 staging.

This is a **build-time** risk (it would surface as a preflight/staging
failure long before any runtime consistency check), not a runtime issue —
which is why the research could not resolve it from source alone.

The task (HITL — requires the host Docker + ROCm env the operator runs):
run an actual `build-and-stage.sh --use-local` build and confirm whether the
`git clean -xdf && git submodule update` lines fail without `.git`. Report:

1. Does the `--use-local` build succeed end-to-end, or fail at
   `Dockerfile:58-59`?
2. If it fails: does the `--use-local` patch need extending to also
   neutralize/replace the `git clean` + `git submodule update` lines (e.g.
   patch them to no-ops), or does the local tree need `.git` preserved
   (contradicting the current `rsync --exclude='.git'`)?
3. If it succeeds: why — are submodules already populated in the local tree
   so `git submodule update` is a no-op, or is `git clean` silently
   non-fatal in this image's git version?

The resulting fact determines whether the implementation PRD must include
extending the `--use-local` Dockerfile patch beyond line 53.
