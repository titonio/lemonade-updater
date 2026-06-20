# lemonade-updater

The agent that keeps a custom-built lemonade-server.ai Docker container
current with upstream by rebasing the fork, resolving conflicts via LLM,
rebuilding, and redeploying.

See [`CONTEXT.md`](./CONTEXT.md) for the project vocabulary and
[`docs/issues/`](./docs/issues/) for the slice-by-slice implementation plan.

## Install

This project uses [`uv`](https://docs.astral.sh/uv/) for Python dependency
management.

```sh
# One-time: install uv (if not already installed)
curl -LsSf https://astral.sh/uv/install.sh | sh

# Sync runtime + dev dependencies into .venv/
uv sync
```

`uv sync` reads `pyproject.toml` and `uv.lock`, creates `.venv/`, and
installs everything pinned by the lockfile. Python 3.11+ is required.

## Run

The CLI is installed as `lemonade-updater` by the entry point declared
in `pyproject.toml`. Run it via `uv run` so the virtual environment is
used automatically:

```sh
uv run lemonade-updater --version
# lemonade-updater 0.1.0
```

A Run is a single execution of the CLI (manual or by cron). All
persistence for a Run lives in `state.db`.

## Dev workflow

The project ships with three quality gates that must pass on every
commit:

```sh
# Format + lint (auto-fix what can be fixed)
uv run ruff check --fix src/ tests/
uv run ruff format src/ tests/

# Type-check in strict mode
uv run pyright src/

# Run the test suite
uv run pytest -v
```

Pre-commit hooks (ruff + ruff-format + pyright) are configured in
`.pre-commit-config.yaml` and run on every commit. Install them once:

```sh
uv run pre-commit install
uv run pre-commit run --all-files   # sanity check the initial state
```

## Layout

```
src/lemonade_updater/
    __init__.py
    cli.py        # Click CLI surface
    config.py     # config.ini loader
    log.py        # JSON-lines logger
    state.py      # SQLite state.db schema + helpers
    errors.py     # typed exceptions
tests/            # pytest tests
docs/             # PRD, ADRs, and the slice-by-slice issue spec
CONTEXT.md        # project glossary (canonical vocabulary)
fixtures/         # real lemonade-sdk clone used by integration slices (slice 003+)
```