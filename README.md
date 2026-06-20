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

## End-to-end demo

This walk-through exercises every layer of the agent end-to-end against
the local test fixture: fetch → backup → rebase → LLM resolve → host
build → docker build → image tag → compose up → smoke tests → state.db
row → exit code.

It assumes you have `uv` on your `PATH` (see [Install](#install)) and a
working Docker daemon if you want to exercise Gates B and C against a
real image. For a fully host-less smoke run, the test suite mocks the
docker CLI; see `tests/cli/test_phase_2_full_pipeline.py` for the
equivalent automated coverage.

### 1. Clone the fixture

The fixture is a depth-1 clone of `lemonade-sdk/lemonade` with a
`lemonade-fork` branch carrying five synthetic commits that each
target a known conflict archetype. Build it under `fixtures/lemonade/`
(skip if it's already present):

```sh
uv run python tests/fixtures/make_fixture.py fixtures/lemonade --clean
```

The script writes `.lemonade-fixture/state.json` next to the fixture's
working tree, recording the upstream SHA and the planted commit SHAs
so the fixture is identified by content rather than timestamp.

### 2. Point `config.ini` at the fixture

Write a `config.ini` at the repo root (or anywhere on disk; pass
`--config` to the CLI):

```ini
[lemonade.repo]
path = /absolute/path/to/lemonade-updater/fixtures/lemonade

[lemonade.rebase]
branch = lemonade-fork

[compose]
file = /absolute/path/to/lemonade-updater/fixtures/lemonade/docker-compose.yml

[smoke]
base_url = http://127.0.0.1:8000
```

`lemonade.repo.path` must be an absolute path to the fork's working
copy. The `[compose]` and `[smoke]` sections are required only if you
want Gate C (compose-up + smoke tests) to run; without them the
orchestrator treats Gate C as skipped and exits 0 once the image is
tagged.

### 3. Run the agent

```sh
uv run lemonade-updater --config ./config.ini run
```

The CLI emits one JSON-lines event per logical step (fetch, backup,
rebase, host_build, docker_build, …). The final line is
`event=executed` for a successful run. A green run exits 0; any gate
or rollback failure exits 1; a rollback that fails after its own
single 30-second backoff retry exits 2.

To preview the plan without making changes, use `dry-run --verbose`:

```sh
uv run lemonade-updater --config ./config.ini dry-run --verbose
```

### 4. Check the run history

```sh
uv run lemonade-updater --config ./config.ini status
```

`status` reads `state.db` and prints the most recent runs as a
fixed-width table:

```
id  started_at                  outcome   stage     upstream  image
--  --------------------------  --------  --------  --------  --------
1   2026-06-20T16:30:14+00:00   success   -         35786c6   sha256:deadbeefcafe
```

Columns: `id`, `started_at`, `outcome`, `stage` (failure_stage or `-`),
`upstream` (short form of `upstream_sha_after`), `image` (short form
of `image_sha_after`).

### 5. Verify the new image is tagged `lemonade:current`

After a successful run the freshly built image is re-tagged so the
docker-compose file references a stable name:

```sh
docker inspect --format='{{.Id}}' lemonade:current
# sha256:deadbeefcafe…

docker images lemonade
# REPOSITORY   TAG       IMAGE ID       CREATED
# lemonade     current   deadbeefcafe   2 minutes ago
# lemonade     35786c6   deadbeefcafe   2 minutes ago   # versioned tag (git SHA)
# lemonade     prev0000  feedbeef…      1 hour ago      # retained for rollback
```

The `lemonade:<git-sha>` versioned tag is retained so Rollback has a
known-good image to re-tag as `current`. Per CONTEXT.md the last five
versioned tags are kept; older ones are pruned on the next successful
Run.

## Production cutover

Slices 002-011 ship the agent on a synthetic fixture under
`fixtures/lemonade/`. Slice 012 is the cutover to the operator's
real fork on production-shape diffs. Three steps.

### 1. Clone the production fork

The fork is the local git working copy of `lemonade-sdk/lemonade`
that holds the operator's custom changes (per CONTEXT.md, the
"Fork"). The agent rebases this onto upstream `main` and rebuilds.
Clone it once:

```sh
git clone https://github.com/<you>/lemonade-fork.git /srv/lemonade-prod
cd /srv/lemonade-prod
git remote add upstream https://github.com/lemonade-sdk/lemonade.git
git fetch upstream
```

The `upstream` remote is what the agent fetches from at the start
of every Run (see [slice 006](docs/issues/2026-06-20-006-conflict-detection-and-rebase-orchestration.md)).

### 2. Point `config.ini` at it

Copy `config.ini.example` to `config.ini` (or wherever you keep
operator config) and edit the two required keys plus the
slice-012 `mode` key:

```ini
[lemonade.repo]
path = /srv/lemonade-prod

[lemonade.rebase]
branch = production

[compose]
file = /srv/lemonade-prod/docker-compose.yml

[smoke]
base_url = http://localhost:8000

[profile]
mode = production
```

`mode = production` is documentation-only -- the orchestrator does
not branch on it -- but it records operator intent so a future
reader of `config.ini` can immediately see which profile this
deployment is running. Defaults to `fixture` for safety.

The default production smoke tests live in
[`docs/production-smoke-tests.yaml`](docs/production-smoke-tests.yaml).
Copy that file to `/srv/lemonade-prod/smoke-tests.yaml` (next to
the compose file) so Gate C can find it. The fixture hits
`GET /live` and `POST /v1/chat/completions` with a 1-token prompt
that returns within ~10s on a freshly-deployed container with a
small model pre-loaded.

### 3. Dry-run, then enable the cron

Before letting the cron touch a production fork, do a one-off
dry-run to confirm the rebase plan is sane and the fork is
reachable:

```sh
uv run lemonade-updater --config /etc/lemonade-updater/config.ini dry-run --verbose
```

The dry-run probes rebase conflicts without mutating the fork
(see [slice 006](docs/issues/2026-06-20-006-conflict-detection-and-rebase-orchestration.md)).
Watch for `would_rebase=true/false` and `would_conflict=true/false`
in the JSON-lines output, and check that the `lemonade.repo.path`
printed by `--verbose` matches the production fork.

When the dry-run is clean, do one full manual `run` so the
operator-facing summary line at the top of the log is the first
production evidence in `state.db`:

```sh
uv run lemonade-updater --config /etc/lemonade-updater/config.ini run
uv run lemonade-updater --config /etc/lemonade-updater/config.ini status
```

Then enable the cron. Slice 011 ships a single daily entry:

```cron
# /etc/cron.d/lemonade-updater
15 4 * * *  lemonade  cd /srv/lemonade-updater && \
  uv run lemonade-updater --config /etc/lemonade-updater/config.ini run \
  >> /var/log/lemonade-updater/cron.log 2>&1
```

Spot-check the run history without opening files:

```sh
# Last 10 runs (operator-facing summary lines).
uv run lemonade-updater --config /etc/lemonade-updater/config.ini log --limit 10

# Tabular view from state.db, with filters.
uv run lemonade-updater --config /etc/lemonade-updater/config.ini history --limit 30
uv run lemonade-updater --config /etc/lemonade-updater/config.ini history --outcome failed --since 2026-06-15
```

The `log` and `history` subcommands are slice-012 additions and
resolve the deferred PRD question about how the operator
surfaces auto-revert activity: every JSON-lines run log has a
single human-readable summary line at the top, and the
operator can grep the log directory without parsing JSON.

### 4. Roll back if needed

The orchestrator auto-reverts on Gate C failure (per CONTEXT.md
and the slice-010 spec). For operator-initiated rollback, the
last-known-good image is the most recent `lemonade:<git-sha>`
versioned tag:

```sh
docker tag lemonade:<prev-sha> lemonade:current
docker compose -f /srv/lemonade-prod/docker-compose.yml up -d
```

The five most recent versioned tags are retained so there is
always a `lemonade:<prev-sha>` to retag (see [End-to-end demo](#end-to-end-demo)).