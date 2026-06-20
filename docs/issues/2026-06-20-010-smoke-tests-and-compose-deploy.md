---
date: 2026-06-20
sequence: 010
slug: smoke-tests-and-compose-deploy
status: implemented
parent: 2026-06-20-001-lemonade-updater-prd
implemented_by_commit: 35786c6
---

# Smoke test runner + compose deploy + Gate C + auto-revert

## Parent

Parent PRD: `~/.hermes/plans/2026-06-20-001-lemonade-updater-prd.md` (lemonade-updater).

## What to build

The deploy + verify + revert phase. After this slice, the agent's
`run` workflow ends with `docker compose up -d`, smoke tests against
the running container, and an auto-revert path on any failure.

- New module: `src/lemonade_updater/smoke.py`:
  - `SmokeTest` Pydantic model: `name`, `method` (GET/POST/PUT/DELETE),
    `path`, `headers` (dict), `body` (dict, JSON-encoded for POST),
    `expected_status` (int), `timeout_seconds` (float).
  - `load_tests(path: Path) -> list[SmokeTest]` — parses
    `smoke-tests.yaml` (using PyYAML).
  - `run_tests(tests: list[SmokeTest], base_url: str) -> SmokeResult` —
    executes each test against `base_url`, returns a `SmokeResult`
    Pydantic model with `passed: bool`, `failures: list[TestFailure]`,
    `duration_seconds: float`. Each test runs in a thread with its
    own timeout (using `requests` with a timeout).
- New module: `src/lemonade_updater/deploy.py`:
  - `compose_up(compose_file: Path, project_name: str) -> None` —
    `docker compose -p <project_name> -f <compose_file> up -d`. Raises
    `DeployError` on failure.
  - `compose_down(compose_file: Path, project_name: str) -> None` —
    `docker compose -p <project_name> -f <compose_file> down`.
- The orchestrator gains the deploy phase after the image-tagging
  phase:
  - `compose_up` with the operator-provided compose file (path from
    `config.ini`, e.g. `compose.yaml`).
  - Run smoke tests against `http://localhost:13305` (or whatever port
    `config.ini` says).
  - On smoke success: exit 0.
  - On smoke failure: trigger rollback (slice 5 primitives), exit 1.
- `config.ini` gains two new keys: `compose.file` (path to compose
  file), `smoke.base_url` (default `http://localhost:13305`).
- Tests:
  - `tests/smoke/test_smoke_runner.py::test_get_live_passes` —
    against a mocked HTTP server returning 200 on `/live`.
  - `tests/smoke/test_smoke_runner.py::test_post_chat_completions_passes`
    — with body validation.
  - `tests/smoke/test_smoke_runner.py::test_timeout_triggers_failure`
    — server hangs, test times out, `SmokeResult.passed == False`.
  - `tests/cli/test_phase_2.py::test_smoke_failure_triggers_revert`
    — fixture where the new image is broken, smoke fails, asserts
    rollback was called and exit 1.

A completed slice is demoable by:
1. Running `lemonade-updater run` against the no-conflict fixture with
   docker + compose available.
2. Watching the agent build the image, tag it, compose-up, run smoke
   tests, exit 0.
3. Then running it against a deliberately broken image (e.g.
   compose-up, but with a smoke test expecting 200 from a path that
   404s).
4. Watching the agent rollback, compose-up the previous image, exit 1.

## Acceptance criteria

- [ ] `smoke.load_tests` parses the default `smoke-tests.yaml`.
- [ ] `smoke.run_tests` executes each test with its own timeout and
      returns a structured `SmokeResult`.
- [ ] `deploy.compose_up` brings up the compose project.
- [ ] Orchestrator wires the deploy + smoke + revert phase into `run`.
- [ ] Smoke failure triggers rollback + exit 1.
- [ ] All smoke-runner unit tests pass.
- [ ] All Phase-2 CLI-seam tests pass.

## Blocked by

- `2026-06-20-008-end-to-end-phase-1-rebase-loop`
- `2026-06-20-009-two-stage-build-and-image-tagging`