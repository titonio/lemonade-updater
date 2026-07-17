---
date: 2026-07-13
sequence: 021
slug: rocmfp4-local-clone-orchestration-and-config-shape
status: open
wayfinder: grilling
parent: 2026-07-13-020-rocmfp4-local-clone-wayfinder-map
assignee: lemonade-updater
blocked_by: []
---

# Orchestration & config shape for the rocmfp4 local-clone step

## Question

How does the new ROCmFP4 fetch-and-build step fit into the Run and into
`config.ini`? Resolve these three together — they are one coherent design
decision area:

1. **Config keys.** Add `[rocmfp4] repo.path` (absolute path to the local
   clone) and `upstream.branch` (default `mtp-rocmfp4-strix`). Is the *presence*
   of `repo.path` what selects `--use-local` mode, or is there an explicit
   `use_local` flag? How does this interact with the existing
   `[rocmfp4] enabled` flag from slice 018?

2. **Old-mode fallback vs replace.** When `[rocmfp4] repo.path` is absent, does
   the orchestrator (a) fall back to the current fresh-clone-in-Docker mode
   (no `--use-local`), (b) error out as a config error, or (c) disable rocmfp4
   staging? This decides whether the change is additive/backward-compatible
   (the synthetic fixture, which has no real rocmfp4 clone, stays green) or a
   replacement of the always-fresh-in-Docker mechanism.

3. **Fetch ownership & sequence.** Does the agent run `git fetch + reset
   --hard` itself (so it can record `rocmfp4_sha_before`/`_after` in
   `state.db` and enforce the dirty-tree guard), or delegate to
   `build-and-stage.sh --pull` (which does it internally but hides the
   before-SHA)? And where in the Run does the fetch sit — alongside the
   lemonade fetch at the start, or just before the staging step (the current
   `4b` position at `workflow.py:1294`)?

**Recommendation:** `repo.path` presence selects `--use-local` mode (no
separate flag); `enabled` stays as the master opt-in. Fall back to the current
fresh-clone mode when `repo.path` is absent (additive; keeps the fixture
green). The agent owns the fetch+reset at the start of the rocmfp4 section
(records sha_before = clone HEAD before fetch, sha_after = origin tip after),
then calls `build-and-stage.sh --use-local` (without `--pull`, since the agent
already pulled) at the current `4b` position.
