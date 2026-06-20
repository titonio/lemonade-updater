---
date: 2026-06-20
sequence: 002
slug: project-bootstrap-and-cli-infra
status: implemented
parent: 2026-06-20-001-lemonade-updater-prd
commit: 6581a5b74d7a05f945f43095bb165d8899cb0c71
---

# Project bootstrap + CLI infrastructure — IMPLEMENTED

## Implementation status

**Completed in commit `6581a5b` on `main`.** TDD vertical slice: 10/10 tests passing, ruff + pyright strict + pre-commit all green.

All 7 acceptance criteria met. See subagent deliverable in commit message for the implementation note about `additional_dependencies` in the pre-commit pyright hook (the spec's `pyrightconfig.json` is exactly as required; only the hook needed extra hints to type-check tests in pre-commit's isolated venv).

## Parent

Parent PRD: `~/.hermes/plans/2026-06-20-001-lemonade-updater-prd.md` (lemonade-updater).

## What to build

The minimum foundation that every other slice depends on:

- `pyproject.toml` declaring the project (name `lemonade-updater`, Python
  ≥ 3.11) and the runtime + dev dependencies (litellm, pydantic, click).
- `uv` lockfile (`uv.lock`) committed.
- Tooling config files: `pyrightconfig.json` (strict mode),
  `pyproject.toml [tool.ruff]` (lint + format rules),
  `.pre-commit-config.yaml` running ruff + pyright on every commit.
- Directory layout:
  ```
  src/lemonade_updater/
      __init__.py
      cli.py        # Click CLI surface
      config.py     # config.ini loader
      log.py        # JSON-lines logger
      state.py      # SQLite state.db schema + helpers
      errors.py     # typed exceptions
  tests/            # pytest tests, populated slice by slice
  docs/issues/      # this directory
  ```
- A working `lemonade-updater --version` command that prints the version
  from `pyproject.toml`. This proves Click is wired up and the CLI
  infrastructure works end-to-end.
- `config.ini` loader (`config.py`) reading `lemonade.repo.path` and
  `lemonade.rebase.branch`, validated, with sensible defaults (fail loud
  if missing — no silent defaults).
- `log.py` emitting one JSON object per line to stdout, with fields
  `ts`, `level`, `event`, plus arbitrary kwargs.
- `state.py` with the SQLite schema from the PRD (the `runs` table) and
  an `init_db()` helper that creates the schema idempotently. Plus a
  `record_run(...)` helper that writes a row atomically.
- `errors.py` defining typed exceptions: `ConfigError`, `GitError`,
  `BudgetExhausted`, `GateFailed(stage: str)`, `RollbackFailed`.
- `README.md` at the repo root documenting: install via `uv sync`,
  run via `lemonade-updater <subcommand>`, dev workflow
  (`uv run pytest`, `uv run ruff check`, `uv run pyright`).
- A pytest test for each piece: `cli.py --version`, `config.py` loader
  happy path + missing-key error, `log.py` shape, `state.py` schema
  creation + atomic row write.

A completed slice is demoable by running
`uv run lemonade-updater --version` and seeing the version string, plus
`uv run pytest` showing all foundation tests pass.

## Acceptance criteria

- [ ] `pyproject.toml` + `uv.lock` exist; `uv sync` produces a working venv.
- [ ] `uv run lemonade-updater --version` prints `lemonade-updater 0.1.0`.
- [ ] `uv run ruff check src/ tests/` exits 0 with no warnings.
- [ ] `uv run pyright src/` exits 0 with strict mode.
- [ ] `uv run pytest tests/test_foundation.py` passes.
- [ ] Pre-commit hooks installed (`uv run pre-commit install`) and pass on the initial commit.
- [ ] `README.md` documents install, run, and dev workflow.

## Blocked by

None — can start immediately.