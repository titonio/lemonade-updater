---
date: 2026-07-13
sequence: 026
slug: install-from-github-consistency-check-research
status: closed
wayfinder: research
parent: 2026-07-13-020-rocmfp4-local-clone-wayfinder-map
assignee:
blocked_by: []
---

# install_from_github() consistency check + version format

## Question

What does the lemonade Dockerfile's `install_from_github()` consistency check
actually require of `backend_versions.json`'s `llamacpp-rocmfp4.rocm` value,
and does `--use-local` (COPY local source instead of `git clone` inside the
image) change what the check sees? Specifically:

1. Read the lemonade Dockerfile(s) under
   `/home/rute/ai/projgit/lemonade/` (including
   `scripts/build-llamacpp-rocmfp4/Dockerfile`) and locate the
   `install_from_github()` function (or whatever consistency check compares
   `backend_versions.json` against the staged backend). Determine the check's
   exact logic: does it compare `backend_versions.json`
   `llamacpp-rocmfp4.rocm` against `contrib/rocmfp4/version.txt`, against a git
   SHA baked into the image, or against something else?

2. What version-string formats pass the check? Would a short-git-SHA string
   (e.g. `4795079b0`) pass, or does it expect a specific pattern like the
   current `b1293`? Is there a regex / parser / equality test?

3. Does building via `--use-local` (the script's `COPY rocmfp4-src/` patch,
   which replaces the `RUN git clone ...` line) remove a git SHA the check
   might otherwise compare against, and does that introduce a new
   consistency-check failure mode under `--use-local`?

Findings determine whether the *rocmfp4 version-string scheme scope* ticket's
SHA-derived version is viable, and whether `--use-local` introduces a new
consistency-check failure mode the PRD must address.

## Research context

- Primary sources are local: `/home/rute/ai/projgit/lemonade/` (the fork) —
  its Dockerfile(s), the `install_from_github()` function, and
  `src/cpp/resources/backend_versions.json`.
- Related: `scripts/build-llamacpp-rocmfp4/build-and-stage.sh` (the staging
  script) and `scripts/build-llamacpp-rocmfp4/Dockerfile` (the rocmfp4 image
  Dockerfile) show how `version.txt` and the source tree get into the image.
- Capture findings as a Markdown file on a throwaway `research/<name>` branch
  per the research skill, and leave a context pointer in a resolution comment
  on this ticket.

## Resolution

Findings: [`docs/research/2026-07-13-install-from-github-consistency-check.md`](../research/2026-07-13-install-from-github-consistency-check.md)

Verdicts:

- **SQ1**: The check is `installed_version != expected_version` at
  `src/cpp/server/backends/backend_utils.cpp:466` — a plain `std::string !=`
  between the image's
  `/root/.cache/lemonade/bin/llamacpp-rocmfp4/rocm/version.txt` (first line,
  read via `getline`) and `backend_versions.json`'s `llamacpp-rocmfp4.rocm`.
  The main lemonade Dockerfile writes `version.txt` FROM
  `backend_versions.json` (`Dockerfile:81-82`), so for a freshly-built image
  the comparison is a tautology — it degrades to "is `version.txt` present and
  non-empty." `contrib/rocmfp4/version.txt` is NOT read at runtime; it's a
  staging record the auto-bump copies into the JSON.
- **SQ2**: A SHA-derived version string IS viable. No regex/parser; any string
  passes as long as both places hold identical bytes (`b1293`, `4795079b0`,
  etc. all work). A mismatch triggers a GitHub download
  (`backend_utils.cpp:556-557`) that 404s for a SHA tag — a hard failure, but
  only reachable if the tautology breaks (user `rocm_bin` override or missing
  `version.txt`), not in the auto-bump flow.
- **SQ3**: `--use-local` introduces NO runtime consistency-check failure mode
  (no `git rev-parse` / `git describe` anywhere in the build pipeline; the
  version is operator-controlled via `BACKEND_VERSION` / `--version`). BUT it
  surfaced a build-time risk: `build-and-stage.sh` patches only
  `Dockerfile:53` (`git clone`), while `Dockerfile:58-59`
  (`git clean -xdf && git submodule update --recursive`) would run against a
  tree with no `.git` (excluded by the `rsync`) and fail under
  `set -euo pipefail`. Graduated to [verify --use-local build survives the
  git clean / git submodule lines](2026-07-13-027-verify-use-local-build-survives-git-clean-submodule.md).

Note: the throwaway `research/<name>` branch step was skipped — the repo is on
`main` with pre-existing uncommitted WIP, so the findings file was left
untracked at `docs/research/` for the operator to commit.
