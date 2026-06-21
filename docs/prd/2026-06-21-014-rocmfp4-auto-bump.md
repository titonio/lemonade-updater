---
date: 2026-06-21
sequence: 014
slug: rocmfp4-auto-bump
status: draft
parent: 2026-06-20-001-lemonade-updater-prd
---

# ROCmFP4 auto-bump: always-fresh semantics

## Problem Statement

Today the lemonade-updater keeps the lemonade C++ codebase current with upstream `lemonade-sdk/lemonade`, but the ROCmFP4 backend — the `llama-rocmfp4-server` binary that the Dockerfile `COPY`s from `contrib/rocmfp4/` — is operator-managed. The upstream build-end-to-end guide (`docs/build-end-to-end.md` step 2) instructs the operator to manually run `scripts/build-llamacpp-rocmfp4/build-and-stage.sh` whenever the rocmfp4-llama upstream moves. In practice this means a daily cron can ship a container whose embedded `llama-rocmfp4-server` is weeks or months stale, because:

1. The operator has to remember to bump `backend_versions.json` `llamacpp-rocmfp4.rocm` after every upstream rocmfp4 change.
2. The orchestrator never runs `build-and-stage.sh` itself; the staged `contrib/rocmfp4/` is whatever the operator last left on disk.
3. The only automated check that exercises the rocmfp4 backend is `binary_sanity` (`docker run --rm lemonade:<sha> lemond --help`), which never invokes the rocmfp4 binary at all.

Result: the cron can silently produce a container that starts cleanly but cannot serve rocmfp4 recipes.

## Solution

Extend the orchestrator with a new pre-Gate-A step that pulls the current `mtp-rocmfp4-strix` HEAD from the rocmfp4-llama upstream, stages the resulting artifacts into `contrib/rocmfp4/`, and updates `backend_versions.json` so the Dockerfile's `install_from_github()` consistency check passes. Every Run is now "always fresh" — zero operator review of upstream rocmfp4 commits. The safety model is the existing rollback path (last 5 `lemonade:<sha>` tags + `refs/lemonade-updater/backup-<ts>`), augmented by an opt-in rocmfp4-specific smoke test that fires only when the rocmfp4 SHA actually changed.

## User Stories

1. As an operator running the cron, I want every Run to produce a container whose `llama-rocmfp4-server` reflects the current rocmfp4-llama upstream, so that I never have to remember to bump versions manually.
2. As an operator running the cron, I want the orchestrator to author the version-pin commit on my fork, so that `backend_versions.json` and the staged `contrib/rocmfp4/version.txt` stay in lockstep with the Dockerfile's consistency check.
3. As an operator running the cron, I want a pre-Gate-A failure (broken rocmfp4 upstream, network error to GitHub, buildx failure) to exit non-zero without rolling back the rebased branch, so that the next Run can retry without redoing conflict resolution.
4. As an operator reading `state.db`, I want to see both the lemonade upstream SHA and the rocmfp4 upstream SHA for every Run, so that I can answer "which rocmfp4 commit is in `lemonade:current` right now?" without leaving the CLI.
5. As an operator debugging a bad rocmfp4 binary, I want the auto-bump commit to be a discrete `git log` entry (not amended into a rebase commit), so that I can see exactly when each version landed and roll it back independently if needed.
6. As an operator running the cron, I want the resolver to handle conflicts in `backend_versions.json` and `contrib/rocmfp4/` like any other conflicted file, so that rebase conflicts on build infrastructure don't require manual intervention.
7. As an operator running the cron, I want a small, targeted prompt addition to teach the resolver that `backend_versions.json` is a semantic file (the `llamacpp-rocmfp4.rocm` field is checked at install time) and `contrib/rocmfp4/` contains staged artifacts the Dockerfile `COPY`s, so that the resolver doesn't "fix" a JSON conflict by producing invalid JSON or wipe the staged artifacts.
8. As an operator with GPU capacity on the smoke host, I want an opt-in rocmfp4-specific smoke test that fires only when the rocmfp4 SHA changed this Run, so that I catch inference-level breakage from bad upstream rocmfp4 commits without paying the cost on every UP_TO_DATE Run.
9. As an operator without GPU capacity on the smoke host, I want the rocmfp4 smoke to be off by default with a clear config knob, so that I'm not forced to run inference I can't afford.
10. As an operator using the `dry-run --verbose` command, I want the planned rocmfp4 bump to appear in the output, so that I can sanity-check what the next Run will do before letting it touch the fork.
11. As an operator rolling back after a bad rocmfp4 binary, I want the existing Rollback semantics to fire on Gate A/B/C failures exactly as today, so that the new preflight step doesn't break the proven rollback safety net.
12. As an operator using the Backup snapshot, I want the backup to be taken pre-rebase (as today), so that rolling back cleanly removes both the LLM-resolved conflict-resolution commits and the auto-bump commit in one `git reset --hard`.
13. As an operator reading the glossary, I want a new `## ROCmFP4 pipeline` section in `CONTEXT.md` that defines **ROCmFP4 staging**, **ROCmFP4 upstream**, and **Auto-bump**, so that future contributors don't conflate the two upstream repos or invent duplicate vocabulary.
14. As a future reader of `docs/adr/`, I want two new ADRs (0005 and 0006) that record why the orchestrator authors commits on the fork and why the deployment posture is always-fresh, so that the next engineer doesn't try to "fix" what was a deliberate design decision.

## Implementation Decisions

- **New pre-Gate-A step** named **ROCmFP4 staging**. Sits between LLM conflict resolution and Gate A. Always runs when configured (no opt-out — the whole feature is "always fresh").
- **No `--use-local`**. The orchestrator invokes `build-and-stage.sh` in its default mode (clone rocmfp4-llama inside the Docker image, no local checkout needed). This eliminates the second-fork management problem and the question of where the local clone lives.
- **Auto-bump commit** is a separate `chore(rocmfp4): bump to <version>` commit on top of the rebased branch head. Authored by `"lemonade-updater <lemonade-updater@localhost>"`. Body includes the rocmfp4 upstream SHA. Lands after the LLM-resolved conflict-resolution commits, so Rollback (`git reset --hard refs/lemonade-updater/backup-<ts>`) cleanly removes both.
- **New failure stage `preflight`**. Distinct from Gate A/B/C. On preflight failure: clear `contrib/rocmfp4/*` so the next Run starts clean, leave the rebased branch intact (the LLM work is preserved), record `outcome=failed stage=preflight`, exit 1, **no Rollback** (the container never came up, so there is no broken container to roll back from).
- **Gate A/B/C failure semantics unchanged**. Rollback fires as today. The bump commit is removed by the branch-reset step of Rollback. The Docker image retag may be a no-op when called pre-Gate-B, but that is existing behavior and is not changed.
- **`state.db` schema gains two nullable columns**: `rocmfp4_sha_before TEXT NULL` and `rocmfp4_sha_after TEXT NULL`. Backward-compatible migration — existing rows from before this PRD have NULL in both. Display truncates to 7 chars in `status` and `history`, matching `upstream_sha_after`.
- **Resolver prompt gets a targeted addition** for two paths: `src/cpp/resources/backend_versions.json` (JSON; `llamacpp-rocmfp4.rocm` field is checked at install time by `install_from_github()`) and `contrib/rocmfp4/` (staged artifacts `COPY`d by the Dockerfile). Otherwise the resolver stays generic — no lemonade-domain hand-holding beyond this addition.
- **Resolver handles binary `contrib/rocmfp4/` conflicts via git's default behavior**: unknown binary conflicts abort the rebase with "binary files differ" before the resolver is invoked. The orchestrator records the failure; the operator handles manually. No special plumbing.
- **New `[smoke] rocmfp4_recipe = <recipe-name>` config key**. Off by default. When set, runs a rocmfp4-specific smoke (`POST /v1/chat/completions` against the named recipe) **only when `rocmfp4_sha_after != rocmfp4_sha_before` this Run**. Runs after the default smoke (which must pass first); failure treats as Gate C failure (Rollback, exit 1).
- **`build-and-stage.sh` invocation via subprocess** (no new Python wrapper module). Tests mock `subprocess.run`. Same pattern as the existing `host_build` / `docker_build` primitives.
- **Resolver prompt addition is snapshot-tested** so the targeted semantic-file guidance doesn't silently regress.

## Testing Decisions

A good test asserts **external behavior** at the existing test seams (CLI exit code, JSON-lines log shape, `state.db` row contents, resolver response shape). It does not assert on intermediate function signatures, private helpers, or command-line argument order beyond what the user-facing CLI already exposes.

- **End-to-end CLI seam (highest, existing)**: `uv run lemonade-updater --config <path> run` against the real fork. Already exercised in the just-completed run. The PRD's definition of done is this seam returning `outcome=success` with a bump commit on `rocmfp4`, a row in `state.db` with both SHAs populated, and `lemonade:current` re-tagged.
- **`dry-run --verbose` seam (existing)**: extends to show the planned rocmfp4 bump (upstream SHA before/after, planned `--version` string, planned commit message). Assertable by parsing the JSON-lines output.
- **`state.db` query seam (existing)**: `status` and `history` commands read `state.db`. Extends to display the new `rocmfp4_sha_before/after` columns, truncated to 7 chars. Assertable by running a synthetic Run and inspecting the table output.
- **Config-parsing seam (existing)**: `load_config()` reads `config.ini`. Extends to parse `[smoke] rocmfp4_recipe` and surface it as a typed field on `SmokeConfig`. Assertable by feeding fixture INI files and checking the typed result.
- **Orchestrator unit-test seam (existing, mocked)**: tests in `tests/cli/` and `tests/resolver/` mock `subprocess.run` and `litellm.completion`. Extends to mock `build-and-stage.sh` invocation and verify (a) the right command runs in the right order, (b) `contrib/rocmfp4/version.txt` is read after the script exits, (c) `backend_versions.json` is updated with the new value, (d) `git commit` is called with the expected message format, (e) the preflight failure path clears `contrib/rocmfp4/*` and skips Rollback.
- **Resolver prompt seam (existing, snapshot-tested)**: the prompt string is assembled by `assemble_base_context`. Extends to a snapshot test that pins the targeted `backend_versions.json` / `contrib/rocmfp4/` addition so it doesn't silently regress.
- **Prior art**: `tests/cli/test_phase_2_full_pipeline.py` (full pipeline with mocked subprocess), `tests/cli/test_backup.py` (rollback semantics), `tests/cli/test_config.py` (config parsing). The new tests follow the same fixture + monkeypatch patterns.

## Out of Scope

- A second-fork management layer for `rocmfp4-llama` itself (with its own rebase, conflict resolution, and backup). The orchestrator treats rocmfp4-llama as a read-only upstream mirror.
- `--use-local` support in the updater. Eliminated by the always-fresh posture.
- Operator-pinned versions in `config.ini`. The whole point is "fresh from upstream, zero operator review."
- A webhook or scheduled pull on `mtp-rocmfp4-strix` outside of Runs. Pulls happen inside the orchestrator's Run sequence.
- Support for backends other than rocmfp4. Other backends (llamacpp vulkan/rocm/cuda/cpu/metal, FLM, whisper, etc.) continue to be versioned via `backend_versions.json` as today, with no auto-bump.
- Migration of the existing `lemonade:CURRENT_IMAGE_SHA` tag style. Tag retention (`lemonade:<git-sha>` and `lemonade:current`) is unchanged.

## Further Notes

- ADRs `0005-auto-bump-rocmfp4-backend-every-run.md` and `0006-always-fresh-rocmfp4-backend.md` record the load-bearing design decisions and should be read before any future change to the pre-Gate-A step.
- The Glossary section `## ROCmFP4 pipeline` in `CONTEXT.md` is the canonical vocabulary for this PRD's domain. Future PRs touching the ROCmFP4 step must use these terms.
- The end-to-end Run is gated on real Docker + ~2 min buildx time. The integration slice that exercises the full pipeline against the real fork is HITL (operator runs it manually and inspects the result); the AFK slices cover the unit-level seams.