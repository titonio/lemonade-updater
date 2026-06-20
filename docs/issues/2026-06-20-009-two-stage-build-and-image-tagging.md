---
date: 2026-06-20
sequence: 009
slug: two-stage-build-and-image-tagging
status: implemented
commit: 04626e5
parent: 2026-06-20-001-lemonade-updater-prd
---

# Two-stage build: Gate B docker build + binary sanity + image tagging + retention

## Parent

Parent PRD: `~/.hermes/plans/2026-06-20-001-lemonade-updater-prd.md` (lemonade-updater).

## What to build

Extend `build.py` with the docker stage, plus the image-tagging
primitives. After this slice, the agent can build the docker image,
sanity-check the binary inside, tag it, and prune old tags — but
does NOT yet compose-up or smoke-test.

- Extend `build.py` with:
  - `docker_build(repo_path: Path) -> BuildResult` — runs
    `docker build -t lemonade:<sha> .` from the repo root. Returns the
    same `BuildResult` shape as `host_build`.
  - `binary_sanity(image: str) -> bool` — runs
    `docker run --rm <image> lemond --help`. Returns True on exit 0.
- New module: `src/lemonade_updater/images.py`:
  - `current_image_sha() -> str | None` — read `lemonade:current` and
    return its underlying SHA, or None if not tagged.
  - `tag_current(sha: str)` — `docker tag lemonade:<sha> lemonade:current`.
  - `prune_old(keep_last_n: int = 5)` — list `lemonade:<sha>` images,
    sort by tag (the SHA encodes the timestamp implicitly via git),
    remove all but the most recent N.
- The orchestrator in `cli.py` (or `workflow.py`) gains the docker
  stage after Gate A:
  - If Gate A passed, run `docker_build`.
  - If docker build succeeds, run `binary_sanity`.
  - If sanity passes, capture the new image SHA. Note: docker image
    SHAs are not git SHAs — they're content-addressable. The mapping
    from git SHA to docker image tag is recorded in state.db.
  - The full Phase-1 workflow now exits 0 on a no-conflict fixture
    with a real docker image built (when docker is available).

Tests:

- `tests/cli/test_build.py::test_docker_build_runs` — gated behind
  `DOCKER_TESTS=1`, runs the actual docker build against the fixture
  and asserts exit 0.
- `tests/cli/test_build.py::test_binary_sanity` — gated behind
  `DOCKER_TESTS=1`, runs `binary_sanity` and asserts True.
- `tests/cli/test_images.py::test_prune_old_keeps_last_5` — mocked
  docker, asserts `prune_old(keep_last_n=5)` removes the right tags.
- `tests/cli/test_images.py::test_current_image_sha` — mocked docker,
  asserts `current_image_sha` returns the right SHA from
  `lemonade:current`.

A completed slice is demoable by running
`uv run lemonade-updater run` against the no-conflict fixture on a
docker-enabled host and observing a real `lemonade:<sha>` image built
and tagged to `lemonade:current`.

## Acceptance criteria

- [ ] `build.docker_build` runs the docker build and returns a
      `BuildResult`.
- [ ] `build.binary_sanity` runs the binary sanity check.
- [ ] `images.prune_old(keep_last_n=5)` retains exactly 5 images when
      7 are present.
- [ ] `images.current_image_sha` correctly resolves `lemonade:current`
      to its underlying image SHA.
- [ ] Docker-gated tests pass when `DOCKER_TESTS=1`.
- [ ] Non-docker tests pass on a host without docker (subprocess
      mocked).

## Blocked by

- `2026-06-20-002-project-bootstrap-and-cli-infra`
- `2026-06-20-008-end-to-end-phase-1-rebase-loop`