---
date: 2026-06-20
sequence: 003
slug: test-fixture-make-fixture-script
status: implemented
parent: 2026-06-20-001-lemonade-updater-prd
commit: 05d2b08566a1b142000cb2dada358d9c4027bb9a
---

# Test fixture: make_fixture.py + reproducibility tests — IMPLEMENTED

## Implementation status

**Completed in commit `05d2b08` on `main`.** TDD vertical slice: 16/16 non-network tests passing + 1 network-gated reproducibility test (skipped by default, enabled with `FIXTURE_NETWORK_TESTS=1`). All 5 conflict archetypes planted: textual-overlap, rename, delete-vs-modify, add-vs-add, build-flag-change. ruff + pyright strict + pre-commit all green.

## Parent

Parent PRD: `~/.hermes/plans/2026-06-20-001-lemonade-updater-prd.md` (lemonade-updater).

## What to build

A `make_fixture.py` script that produces a self-contained lemonade fixture
on demand, plus pytest tests that prove the fixture is reproducible.

The fixture is a real lemonade clone (depth=1 from
`https://github.com/lemonade-sdk/lemonade`) with:

- A clean `main` checkout at the upstream HEAD at fixture-creation time.
- A local-only `lemonade-fork` branch with a small set of synthetic
  custom commits that:
  - Touch only build-system files (`Dockerfile`, `docker-compose.yml`,
    dependency manifests, `CMakeLists.txt`, `setup.sh`) so the conflict
    surface is bounded.
  - Plant **3–5 conflict archetypes** (specific commits chosen so each
    archetype can be triggered deterministically). The exact list is
    implementation work, but the canonical archetypes to cover are:
    1. **Textual overlap** — both sides change the same line of a build
       file.
    2. **Rename** — upstream renames a target in `CMakeLists.txt`,
       fork renames a different target.
    3. **Delete-vs-modify** — upstream deletes a section in
       `Dockerfile`, fork modifies that section.
    4. **Add-vs-add** — both upstream and fork add a new dependency
       block to `setup.sh`.
    5. **Build-flag change** — upstream flips a CMake flag, fork flips
       the same flag in the opposite direction.

- A `state.json` (in the fixture's `.lemonade-fixture/` directory) that
  records the planted SHAs and the upstream SHA at creation time, so
  tests can identify the fixture by content rather than by timestamp.

- A `--clean` flag that wipes the fixture before recreating.

A completed slice is demoable by running
`uv run python tests/fixtures/make_fixture.py /tmp/lemonade-fixture`
twice and observing identical `state.json` outputs.

## Acceptance criteria

- [ ] `tests/fixtures/make_fixture.py` exists and is invocable as a script.
- [ ] Running the script twice on the same target path produces identical
      `state.json` (modulo timestamp).
- [ ] The fixture's `lemonade-fork` branch has 3+ synthetic commits
      covering at least 3 of the 5 conflict archetypes listed in the
      PRD's "Phase 0 conflict archetypes" open question.
- [ ] Pytest test `tests/fixtures/test_make_fixture.py::test_reproducibility`
      passes — runs the script twice, asserts `state.json` is byte-equal.
- [ ] Pytest test `tests/fixtures/test_make_fixture.py::test_archetypes_present`
      passes — runs the script once, asserts each planted commit's
      `git show <sha>` includes the expected archetype marker.
- [ ] A pytest fixture `tmp_lemonade_fixture` (in `tests/conftest.py`)
      automatically creates and tears down the fixture for tests that
      request it.

## Blocked by

- `2026-06-20-002-project-bootstrap-and-cli-infra` (needs the package
  layout, pyproject, and uv working before the fixture script can be
  installed as a dev tool)