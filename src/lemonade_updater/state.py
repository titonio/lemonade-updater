"""SQLite-backed persistence for lemonade-updater Runs.

A Run is a single execution of the CLI (manual or by cron). Each Run
produces one row in the ``runs`` table recording the outcome of the
Rebase, the SHA values before/after, and Conflict resolution metrics.

Per CONTEXT.md, all persistence lives in state.db; the agent is
otherwise stateless between Runs. The schema is fixed by the PRD and
is created idempotently by :func:`init_db`. :func:`record_run` writes
one row atomically (single transaction, single statement).
"""

from __future__ import annotations

import sqlite3
from pathlib import Path
from typing import Any

# Default state.db lives in the cwd. Overridable per-call for tests.
DEFAULT_DB_PATH = Path("./state.db")

# Outcome values written to runs.outcome.
OUTCOME_SUCCESS = "success"
OUTCOME_FAILED = "failed"
OUTCOME_ABORTED = "aborted"

# Failure-stage values written to runs.failure_stage. May be NULL when
# the Run succeeded or was aborted before any stage produced output.
FAILURE_STAGE_REBASE = "rebase"
FAILURE_STAGE_RESOLVE = "resolve"
FAILURE_STAGE_GATE_A = "gate_a"
FAILURE_STAGE_GATE_B = "gate_b"
FAILURE_STAGE_GATE_C = "gate_c"
FAILURE_STAGE_ROLLBACK = "rollback"
FAILURE_STAGE_PREFLIGHT = "preflight"

# Columns documented in the PRD for the runs table. The order here is
# the on-disk column order; ``record_run`` inserts by name.
_RUNS_COLUMNS: tuple[str, ...] = (
    "id",
    "started_at",
    "finished_at",
    "outcome",
    "failure_stage",
    "upstream_sha_before",
    "upstream_sha_after",
    "image_sha_before",
    "image_sha_after",
    "rocmfp4_sha_before",
    "rocmfp4_sha_after",
    "rebase_commits",
    "conflicts_total",
    "conflicts_resolved_by_llm",
    "llm_calls",
    "notes",
)

_DDL = """
CREATE TABLE IF NOT EXISTS runs (
    id                      INTEGER PRIMARY KEY AUTOINCREMENT,
    started_at              TEXT    NOT NULL,
    finished_at             TEXT,
    outcome                 TEXT    NOT NULL,
    failure_stage           TEXT,
    upstream_sha_before     TEXT,
    upstream_sha_after      TEXT,
    image_sha_before        TEXT,
    image_sha_after         TEXT,
    rocmfp4_sha_before      TEXT,
    rocmfp4_sha_after       TEXT,
    rebase_commits          INTEGER NOT NULL DEFAULT 0,
    conflicts_total         INTEGER NOT NULL DEFAULT 0,
    conflicts_resolved_by_llm INTEGER NOT NULL DEFAULT 0,
    llm_calls               INTEGER NOT NULL DEFAULT 0,
    notes                   TEXT
)
"""

# Columns added in slice 016 via additive ``ALTER TABLE ADD COLUMN``
# migration. The migration is safe to run repeatedly: it only adds
# columns that are not already present.
_SLICE_016_MIGRATION_COLUMNS: tuple[tuple[str, str], ...] = (
    ("rocmfp4_sha_before", "TEXT"),
    ("rocmfp4_sha_after", "TEXT"),
)


def _migrate(conn: sqlite3.Connection) -> None:
    """Add slice-016 columns to an existing ``runs`` table if missing.

    Idempotent: inspects ``PRAGMA table_info(runs)`` and only issues
    ``ALTER TABLE`` for columns not already present. Pre-existing
    rows are untouched (NULL by default).
    """
    existing = {row[1] for row in conn.execute("PRAGMA table_info(runs)").fetchall()}
    for name, decl in _SLICE_016_MIGRATION_COLUMNS:
        if name in existing:
            continue
        conn.execute(f"ALTER TABLE runs ADD COLUMN {name} {decl}")


def init_db(path: Path = DEFAULT_DB_PATH) -> None:
    """Create the runs schema at ``path`` if it does not already exist.

    Idempotent: calling this on an already-initialised database is a
    no-op (uses ``CREATE TABLE IF NOT EXISTS``) followed by an
    additive migration that adds any slice-016 columns missing from
    an older ``runs`` table.

    Args:
        path: Path to the SQLite database file. Parent directories
            are created if missing. Defaults to ``./state.db``.
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    with sqlite3.connect(path) as conn:
        conn.executescript(_DDL)
        _migrate(conn)
        conn.commit()


def record_run(
    path: Path,
    *,
    started_at: str,
    outcome: str,
    finished_at: str | None = None,
    failure_stage: str | None = None,
    upstream_sha_before: str | None = None,
    upstream_sha_after: str | None = None,
    image_sha_before: str | None = None,
    image_sha_after: str | None = None,
    rocmfp4_sha_before: str | None = None,
    rocmfp4_sha_after: str | None = None,
    rebase_commits: int = 0,
    conflicts_total: int = 0,
    conflicts_resolved_by_llm: int = 0,
    llm_calls: int = 0,
    notes: str | None = None,
) -> int:
    """Insert one row into the ``runs`` table atomically.

    A single INSERT statement runs inside an implicit transaction; if
    the statement fails, no row is left behind. Returns the new row's
    ``id``.

    Args:
        path: SQLite database file. Schema is created if absent.
        started_at: ISO-8601 timestamp marking Run start (required).
        outcome: One of ``OUTCOME_SUCCESS``, ``OUTCOME_FAILED``,
            ``OUTCOME_ABORTED``.
        finished_at: ISO-8601 timestamp marking Run end (optional).
        failure_stage: Which stage failed (if any).
        upstream_sha_before: Upstream HEAD before the Rebase.
        upstream_sha_after: Upstream HEAD after the Rebase.
        image_sha_before: Versioned tag of the running image before.
        image_sha_after: Versioned tag of the built image after.
        rocmfp4_sha_before: ROCmFP4 upstream SHA before the staging step.
            ``None`` when the ROCmFP4 pipeline is not configured.
        rocmfp4_sha_after: ROCmFP4 upstream SHA after a successful staging
            step. ``None`` when the pipeline did not run or staging
            failed before commit.
        rebase_commits: Number of upstream commits applied.
        conflicts_total: Total conflicts produced by the Rebase.
        conflicts_resolved_by_llm: Conflicts resolved by the LLM.
        llm_calls: Total LLM tool calls during the Run.
        notes: Free-form operator notes.

    Returns:
        The autoincrement ``id`` of the newly inserted Run row.
    """
    init_db(path)

    fields: dict[str, Any] = {
        "started_at": started_at,
        "outcome": outcome,
        "finished_at": finished_at,
        "failure_stage": failure_stage,
        "upstream_sha_before": upstream_sha_before,
        "upstream_sha_after": upstream_sha_after,
        "image_sha_before": image_sha_before,
        "image_sha_after": image_sha_after,
        "rocmfp4_sha_before": rocmfp4_sha_before,
        "rocmfp4_sha_after": rocmfp4_sha_after,
        "rebase_commits": rebase_commits,
        "conflicts_total": conflicts_total,
        "conflicts_resolved_by_llm": conflicts_resolved_by_llm,
        "llm_calls": llm_calls,
        "notes": notes,
    }

    columns = ", ".join(_RUNS_COLUMNS[1:])  # skip auto 'id'
    placeholders = ", ".join(f":{name}" for name in _RUNS_COLUMNS[1:])
    sql = f"INSERT INTO runs ({columns}) VALUES ({placeholders})"

    with sqlite3.connect(path) as conn:
        cur = conn.execute(sql, fields)
        conn.commit()
        last_rowid: int | None = cur.lastrowid
        assert last_rowid is not None, "INSERT into autoincrement column must return id"
        return last_rowid


def get_last_successful_upstream_sha(path: Path) -> str | None:
    """Return the ``upstream_sha_after`` of the most recent successful Run.

    Used by the slice-004 short-circuit: if the freshly fetched upstream
    SHA matches the SHA recorded by the last successful Run, the agent
    can skip the Rebase. A ``None`` return means no successful Run has
    ever been recorded (so the next Run must execute, not skip).

    Args:
        path: SQLite database file. Schema is created if absent.

    Returns:
        The ``upstream_sha_after`` string from the most recent row with
        ``outcome = 'success'`` (by ``started_at`` descending), or
        ``None`` if no such row exists.
    """
    init_db(path)

    with sqlite3.connect(path) as conn:
        row = conn.execute(
            """
            SELECT upstream_sha_after FROM runs
            WHERE outcome = ? AND upstream_sha_after IS NOT NULL
            ORDER BY started_at DESC, id DESC
            LIMIT 1
            """,
            (OUTCOME_SUCCESS,),
        ).fetchone()

    if row is None:
        return None
    return row[0]


def get_last_successful_rocmfp4_sha(path: Path) -> str | None:
    """Return the ``rocmfp4_sha_after`` of the most recent successful Run.

    Used by slice 017's rocmfp4 smoke gate: the orchestrator compares
    ``rocmfp4_sha_after`` of THIS Run to the most-recent successful
    Run's ``rocmfp4_sha_after`` (which is the prior Run's "after").
    A difference means the ROCmFP4 upstream moved and the staging
    step produced a new build, so the rocmfp4 smoke should fire.

    Args:
        path: SQLite database file. Schema is created if absent.

    Returns:
        The ``rocmfp4_sha_after`` string from the most recent row with
        ``outcome = 'success'`` (by ``started_at`` descending), or
        ``None`` if no such row exists or the column is NULL.
    """
    init_db(path)

    with sqlite3.connect(path) as conn:
        row = conn.execute(
            """
            SELECT rocmfp4_sha_after FROM runs
            WHERE outcome = ? AND rocmfp4_sha_after IS NOT NULL
            ORDER BY started_at DESC, id DESC
            LIMIT 1
            """,
            (OUTCOME_SUCCESS,),
        ).fetchone()

    if row is None:
        return None
    return row[0]


def list_recent_runs(
    path: Path,
    *,
    limit: int = 5,
    outcome: str | None = None,
    since: str | None = None,
) -> list[dict[str, Any]]:
    """Return the most recent ``limit`` runs as a list of dicts.

    Each dict has the same keys as the ``runs`` table columns
    (``id``, ``started_at``, ``finished_at``, ``outcome``,
    ``failure_stage``, ``upstream_sha_before``, ``upstream_sha_after``,
    ``image_sha_before``, ``image_sha_after``, ``rocmfp4_sha_before``,
    ``rocmfp4_sha_after``, ``rebase_commits``, ``conflicts_total``,
    ``conflicts_resolved_by_llm``, ``llm_calls``, ``notes``). Returned
    in reverse-chronological order (newest first). The ``status`` and
    ``history`` subcommands use this to render a human-readable table.

    Args:
        path: SQLite database file. Schema is created if absent.
        limit: Maximum number of rows to return.
        outcome: Optional filter; when set, only rows whose
            ``outcome`` column matches this literal are returned
            (e.g. ``state.OUTCOME_FAILED``).
        since: Optional ISO date (YYYY-MM-DD) lower bound on
            ``started_at``; rows with ``started_at < since`` are
            excluded. Compared lexicographically -- ``started_at``
            is stored in ISO-8601 form, so a date-only prefix sorts
            correctly.
    """
    init_db(path)

    clauses: list[str] = []
    params: list[Any] = []
    if outcome is not None:
        clauses.append("outcome = ?")
        params.append(outcome)
    if since is not None:
        clauses.append("started_at >= ?")
        params.append(since)

    where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
    columns_clause = ", ".join(_RUNS_COLUMNS)
    params.append(limit)
    with sqlite3.connect(path) as conn:
        rows = conn.execute(
            f"SELECT {columns_clause} FROM runs {where} ORDER BY id DESC LIMIT ?",
            params,
        ).fetchall()

    result: list[dict[str, Any]] = []
    for row in rows:
        result.append({col: row[idx] for idx, col in enumerate(_RUNS_COLUMNS)})
    return result
