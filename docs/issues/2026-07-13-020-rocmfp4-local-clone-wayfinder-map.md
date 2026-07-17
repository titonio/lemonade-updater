---
date: 2026-07-13
sequence: 020
slug: rocmfp4-local-clone-wayfinder-map
status: open
wayfinder: map
---

# ROCmFP4 local-clone update, build, and inclusion — wayfinder map

## Destination

A fully-specified PRD (`docs/prd/2026-07-13-020-rocmfp4-local-clone.md`) plus a
superseding **ADR-0007** that extend lemonade-updater's ROCmFP4 pipeline to
maintain the operator's existing `rocmfp4-llama` clone
(`/home/rute/ai/projgit/rocmfp4-llama`) as a **tracking clone** — `git fetch +
reset --hard origin/mtp-rocmfp4-strix` each Run, with a dirty-tree guard — and
build the ROCmFP4 backend from that local source via
`build-and-stage.sh --use-local`, staging into `contrib/rocmfp4/` and
auto-bumping on the lemonade fork as today. This supersedes ADR-0006's
in-Docker-fresh-clone mechanism while preserving its always-fresh semantics
(always current upstream, zero operator review). The map is done when the PRD
is specified enough for the implement skill to slice it into implementation
slices (020+) — i.e. nothing left to **decide** before someone goes and builds
it.

## Notes

- **Domain**: lemonade-updater ROCmFP4 pipeline. Consult `CONTEXT.md`
  (`## ROCmFP4 pipeline`), ADR-0005/0006, and the slice 015-019 issues for
  established vocabulary and decisions.
- **Skills every session should consult**: `/grilling` + `/domain-modeling`
  (this is a decision map, not a build plan). Update `CONTEXT.md` and ADRs
  inline as decisions crystallize; offer ADRs sparingly per the domain-modeling
  skill's three-criteria test.
- **Repo conventions**: issues are files in `docs/issues/`
  (`YYYY-MM-DD-NNN-slug.md`, frontmatter `date`/`sequence`/`slug`/`status`/
  `parent`/`blocked_by`); PRDs in `docs/prd/`; ADRs in `docs/adr/`. Wayfinder
  tickets add a `wayfinder: <type>` field (`grilling`/`research`/`prototype`/
  `task`) and a `## Question` body — they are decision artifacts, NOT
  implementation slices (no acceptance-criteria section). Quality gates:
  `uv run ruff check --fix src/ tests/`, `uv run ruff format src/ tests/`,
  `uv run pyright src/`, `uv run pytest -v`.
- **Standing preferences (settled during destination-naming)**:
  - Tracking-only — no custom rocmfp4 commits, no LLM resolver for rocmfp4;
    the lemonade-side rebase+resolver loop is **not** mirrored.
  - Path A — Docker build from the local source checkout via `--use-local`;
    the host `build-strix-rocmfp4/` CMake build dir is **not** used.
  - Agent manages the operator's existing clone (`ROCMFP4_ROOT` =
    `/home/rute/ai/projgit/rocmfp4-llama`), consistent with the lemonade-fork
    pattern; a dirty-tree guard protects uncommitted tracked-file edits.
- **State already in place** (no schema change anticipated): `state.db` has
  `rocmfp4_sha_before`/`rocmfp4_sha_after` columns (slice 016) and
  `state.get_last_successful_rocmfp4_sha()`; the agent-owned fetch populates
  them (sha_before = clone HEAD before fetch, sha_after = origin tip after).
- **Smoke gate preserved by design**: the rocmfp4 smoke (slice 017, gated on
  `rocmfp4_sha_after != rocmfp4_sha_before`) is unchanged; agent-owned fetch
  only changes how the SHAs are obtained (clone HEAD before/after vs the current
  `git ls-remote`).

## Decisions so far

- [install_from_github() consistency check + version format](2026-07-13-026-install-from-github-consistency-check-research.md) — the runtime check is a tautology (`version.txt` is written from `backend_versions.json` at `Dockerfile:81-82`, so any matching string passes; a SHA-derived version is viable); `--use-local` adds no runtime consistency-check failure mode, but surfaced a build-time risk (see [verify --use-local build survives the git clean / git submodule lines](2026-07-13-027-verify-use-local-build-survives-git-clean-submodule.md)).

## Not yet specified

- **Concurrent operator + agent access to the rocmfp4 clone.** If the operator
  runs `scripts/build-strix-rocmfp4-mtp.sh` (a host CMake build) at the same
  moment the agent does `reset --hard`, the source tree changes under the
  running build. Edge case; can't ticket sharply until the basic fetch+build
  loop exists and the failure mode is observed. Revisit after the
  implementation slices land.
- **rocmfp4 Docker image pruning.** Each Run rebuilds `rocmfp4-strix:latest`
  via `docker buildx` (and leaves buildx artifacts). Disk growth over time.
  Not specifiable until the build-cadence and image-retention policy for the
  rocmfp4 image is decided — may fold into the existing 5-versioned-tag
  retention or stay separate.

## Out of scope

- **Host build staged directly (Path B).** Build the binary on the host via
  `cmake --build build-strix-rocmfp4/` and stage the host binary + `.so` files
  + host `/opt/rocm/lib` into `contrib/rocmfp4/`, bypassing the rocmfp4 Docker
  image build. Ruled out for this effort: couples the container's ROCm runtime
  to the host's ROCm install and needs new staging logic not present in
  `build-and-stage.sh`. Path A (Docker build from local source) chosen instead
  for the clean-room ROCm env and tested-script reuse.
- **Fork-with-custom-changes for rocmfp4-llama.** A second full rebase loop
  with LLM conflict resolution, its own backup/rollback, and its own
  verification gates — mirroring the lemonade side. Ruled out: the
  rocmfp4-llama clone is a tracking clone with zero custom commits; there are
  no custom changes to preserve. (If custom rocmfp4 changes are needed later,
  that is a fresh effort, not a resumption of this one.)
- **Separate agent-owned rocmfp4 clone.** A distinct clone (e.g. under
  `lemonade-updater/rocmfp4-clone`) that the agent fetches+resets, leaving the
  operator's dev clone untouched. Ruled out: duplicates the llama.cpp tree on
  disk (~1GB+) and means two clones that can drift. Managing the operator's
  existing clone (with a dirty-tree guard) is consistent with the lemonade-fork
  pattern and avoids duplication.
