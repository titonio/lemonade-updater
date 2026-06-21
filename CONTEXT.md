# lemonade-updater

The agent that keeps a custom-built lemonade-server.ai Docker container current
with upstream by rebasing the fork, resolving conflicts via LLM, rebuilding,
and redeploying.

## Rebase loop

**Fork**:
The local git working copy of lemonade-server.ai that holds the user's custom
changes. The agent rebases this onto upstream `main`.
_Avoid_: custom-branch-repo, lemonade-clone

**Upstream**:
The remote `lemonade-sdk/lemonade` repository, branch `main`. The agent fetches
from upstream and uses its HEAD as the rebase target.
_Avoid_: source, origin

**Rebase**:
The operation the agent runs to integrate upstream changes into the fork.
Conflicts produced by this operation are resolved by the LLM.
_Avoid_: merge, sync

**Conflict resolution budget**:
The per-conflict cap on LLM tool calls (15) and verification-gate retries
(2). Exhausted budget triggers a whole-rebase abort, not a "skip and continue."
_Avoid_: max-attempts, retry-policy

## Safety

**Backup**:
A pre-rebase snapshot capturing both the running Docker image (`lemonade:<sha>`)
and the fork's branch state (`refs/lemonade-updater/backup-<ts>` plus a git
bundle). Removed only after smoke tests pass.
_Avoid_: snapshot, checkpoint

**Rollback**:
Restoring the previous Backup. For the image: `docker tag <prev-sha> lemonade:current && docker compose up -d`.
For the branch: `git reset --hard refs/lemonade-updater/backup-<ts>` and
restore the bundle.
_Avoid_: revert, undo

**Smoke test**:
An HTTP probe defined in `smoke-tests.yaml` (method, path, expected status,
timeout). Default fixture: `GET /live` and `GET /v1/models`. Default
production: `GET /live` and `POST /v1/chat/completions` with a tiny prompt.
First failure or timeout triggers Rollback.
_Avoid_: healthcheck, liveness-probe

**Verification gate**:
One of three checkpoints in the deploy pipeline:
- Gate A: host `cmake --build` exits 0 after conflict resolution.
- Gate B: `docker build` succeeds and `docker run --rm lemonade:current lemond --help` exits 0.
- Gate C: docker-compose is up and all smoke tests pass.
Any failure at any gate triggers Rollback and a non-zero exit.
_Avoid_: build-step, checkpoint

## Build & deploy

**Two-stage build**:
The split between Stage 1 (host cmake build, fast, gates conflict-resolution
quality) and Stage 2 (full docker build, slow, gates deployability). Stage 2
only runs if Stage 1 passes.
_Avoid_: incremental-build, layered-build

**Mutable tag**:
The `lemonade:current` Docker image tag that the docker-compose file always
references. Every successful build re-tags the new image to `current`;
rollback re-tags the previous image.
_Avoid_: latest, active-tag

**Versioned tag**:
The `lemonade:<git-sha>` form of every successful image, retained for the
last 5 deploys so Rollback has something to retag.
_Avoid_: immutable-tag, pinned-tag

## ROCmFP4 pipeline

**ROCmFP4 staging**:
The pre-Gate-A step that runs `scripts/build-llamacpp-rocmfp4/build-and-stage.sh`
(without `--use-local`) to clone the upstream `mtp-rocmfp4-strix` HEAD, build
the ROCmFP4 llama-server binary + libs, and stage them into `contrib/rocmfp4/`.
Always runs when configured, regardless of whether the lemonade-side rebase
had conflicts. Replaces the operator's manual `build-and-stage.sh` invocation
from `docs/build-end-to-end.md` step 2.
_Avoid_: rocm-build, backend-build, fp4-stage

**ROCmFP4 upstream**:
The `charlie12345/rocmfp4-llama` repository, branch `mtp-rocmfp4-strix`. The
agent fetches its HEAD during ROCmFP4 staging and records the SHA in
`state.db` as `rocmfp4_sha_after`. Distinct from **Upstream**
(lemonade-sdk/lemonade).
_Avoid_: backend-source, fp4-origin

**Auto-bump**:
The commit authored by the orchestrator on the fork after a successful
ROCmFP4 staging, of the form `chore(rocmfp4): bump to <version>`. Updates
`src/cpp/resources/backend_versions.json` `llamacpp-rocmfp4.rocm` so the
Dockerfile's `install_from_github()` consistency check passes against the
staged `contrib/rocmfp4/version.txt`. Authored by the agent identity
`"lemonade-updater <lemonade-updater@localhost>"`.
_Avoid_: bump-commit, version-pin, backend-pin

## Agent runtime

**Run**:
A single execution of the agent's CLI, invoked either by cron (default: daily)
or manually. Runs are independent and stateless; all persistence lives in
`state.db`.
_Avoid_: invocation, execution

**Resolution attempt**:
One invocation of the LLM resolver for a single conflict. The attempt may
include multiple tool calls (up to the conflict resolution budget) and may
be retried (up to 2 times) on Gate A failure.
_Avoid_: try, iteration

## Configuration

**config.ini**:
The runtime configuration file at the project root. At minimum contains
`lemonade.repo.path` (absolute path to the fork) and `lemonade.rebase.branch`
(branch name within the fork). Read via Python's `configparser` stdlib.
_Avoid_: settings, env-vars