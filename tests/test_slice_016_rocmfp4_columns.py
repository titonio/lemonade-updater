"""Tests for slice 016: preflight failure stage + state.db rocmfp4 columns.

Adds two nullable columns to the ``runs`` table for the ROCmFP4 upstream
SHA before/after each Run (``rocmfp4_sha_before`` and ``rocmfp4_sha_after``),
plumbs them through :func:`state.record_run`, and exposes a new
``FAILURE_STAGE_PREFLIGHT`` failure-stage value. The migration is
additive: pre-existing ``state.db`` files from before this slice load
cleanly with both new columns NULL by default.
"""

from __future__ import annotations

import sqlite3
from pathlib import Path

from lemonade_updater import state


def _runs_columns(db_path: Path) -> set[str]:
    with sqlite3.connect(db_path) as conn:
        return {row[1] for row in conn.execute("PRAGMA table_info(runs)").fetchall()}


# ---------------------------------------------------------------------------
# Migration: additive ALTER TABLE for the two new columns.
# ---------------------------------------------------------------------------


def test_init_db_adds_rocmfp4_sha_columns_on_fresh_db(tmp_path: Path) -> None:
    """A fresh ``state.db`` has the two new rocmfp4 columns after init_db."""
    db_path = tmp_path / "state.db"
    state.init_db(db_path)

    cols = _runs_columns(db_path)
    assert "rocmfp4_sha_before" in cols
    assert "rocmfp4_sha_after" in cols


def test_init_db_migrates_legacy_db_without_rocmfp4_columns(tmp_path: Path) -> None:
    """Opening a ``state.db`` written by a pre-slice-016 build adds the columns."""
    db_path = tmp_path / "state.db"

    # Recreate the pre-slice-016 schema by hand and insert a row.
    legacy_ddl = """
    CREATE TABLE runs (
        id                      INTEGER PRIMARY KEY AUTOINCREMENT,
        started_at              TEXT    NOT NULL,
        finished_at             TEXT,
        outcome                 TEXT    NOT NULL,
        failure_stage           TEXT,
        upstream_sha_before     TEXT,
        upstream_sha_after      TEXT,
        image_sha_before        TEXT,
        image_sha_after         TEXT,
        rebase_commits          INTEGER NOT NULL DEFAULT 0,
        conflicts_total         INTEGER NOT NULL DEFAULT 0,
        conflicts_resolved_by_llm INTEGER NOT NULL DEFAULT 0,
        llm_calls               INTEGER NOT NULL DEFAULT 0,
        notes                   TEXT
    )
    """
    with sqlite3.connect(db_path) as conn:
        conn.executescript(legacy_ddl)
        conn.execute(
            "INSERT INTO runs (started_at, outcome, upstream_sha_after) "
            "VALUES (?, ?, ?)",
            ("2026-06-01T10:00:00+00:00", "success", "legacy-sha"),
        )
        conn.commit()

    # Pre-condition: legacy columns only.
    assert "rocmfp4_sha_before" not in _runs_columns(db_path)
    assert "rocmfp4_sha_after" not in _runs_columns(db_path)

    # Run init_db -- it must migrate the schema, not blow up.
    state.init_db(db_path)

    cols = _runs_columns(db_path)
    assert "rocmfp4_sha_before" in cols
    assert "rocmfp4_sha_after" in cols


def test_init_db_migration_leaves_existing_rows_with_null_rocmfp4(tmp_path: Path) -> None:
    """After migration, pre-existing rows have NULL in both new columns."""
    db_path = tmp_path / "state.db"

    legacy_ddl = """
    CREATE TABLE runs (
        id                      INTEGER PRIMARY KEY AUTOINCREMENT,
        started_at              TEXT    NOT NULL,
        finished_at             TEXT,
        outcome                 TEXT    NOT NULL,
        failure_stage           TEXT,
        upstream_sha_before     TEXT,
        upstream_sha_after      TEXT,
        image_sha_before        TEXT,
        image_sha_after         TEXT,
        rebase_commits          INTEGER NOT NULL DEFAULT 0,
        conflicts_total         INTEGER NOT NULL DEFAULT 0,
        conflicts_resolved_by_llm INTEGER NOT NULL DEFAULT 0,
        llm_calls               INTEGER NOT NULL DEFAULT 0,
        notes                   TEXT
    )
    """
    with sqlite3.connect(db_path) as conn:
        conn.executescript(legacy_ddl)
        conn.execute(
            "INSERT INTO runs (started_at, outcome, upstream_sha_after) "
            "VALUES (?, ?, ?)",
            ("2026-06-01T10:00:00+00:00", "success", "legacy-sha"),
        )
        conn.commit()

    state.init_db(db_path)

    with sqlite3.connect(db_path) as conn:
        row = conn.execute(
            "SELECT rocmfp4_sha_before, rocmfp4_sha_after FROM runs"
        ).fetchone()
    assert row == (None, None)


# ---------------------------------------------------------------------------
# record_run accepts the two new kwargs.
# ---------------------------------------------------------------------------


def test_record_run_accepts_rocmfp4_shas(tmp_path: Path) -> None:
    """record_run() accepts rocmfp4_sha_before/after kwargs and persists them."""
    db_path = tmp_path / "state.db"

    run_id = state.record_run(
        db_path,
        started_at="2026-06-21T10:00:00+00:00",
        outcome=state.OUTCOME_SUCCESS,
        rocmfp4_sha_before="abc1234",
        rocmfp4_sha_after="def5678",
    )

    with sqlite3.connect(db_path) as conn:
        row = conn.execute(
            "SELECT rocmfp4_sha_before, rocmfp4_sha_after FROM runs WHERE id = ?",
            (run_id,),
        ).fetchone()
    assert row == ("abc1234", "def5678")


def test_record_run_without_rocmfp4_shas_leaves_them_null(tmp_path: Path) -> None:
    """A record_run() call with no rocmfp4 SHAs leaves the new columns NULL."""
    db_path = tmp_path / "state.db"

    run_id = state.record_run(
        db_path,
        started_at="2026-06-21T10:00:00+00:00",
        outcome=state.OUTCOME_SUCCESS,
        upstream_sha_after="upstream-sha",
    )

    with sqlite3.connect(db_path) as conn:
        row = conn.execute(
            "SELECT rocmfp4_sha_before, rocmfp4_sha_after FROM runs WHERE id = ?",
            (run_id,),
        ).fetchone()
    assert row == (None, None)


# ---------------------------------------------------------------------------
# FAILURE_STAGE_PREFLIGHT constant + recorded failure_stage='preflight'.
# ---------------------------------------------------------------------------


def test_failure_stage_preflight_constant_value() -> None:
    """FAILURE_STAGE_PREFLIGHT exists and its string is ``'preflight'``."""
    assert state.FAILURE_STAGE_PREFLIGHT == "preflight"


def test_failed_preflight_run_records_failure_stage_and_before_only(tmp_path: Path) -> None:
    """A failed preflight Run records ``failure_stage='preflight'``,
    with ``rocmfp4_sha_before`` populated and ``rocmfp4_sha_after`` NULL
    (staging failed before the upstream bump).
    """
    db_path = tmp_path / "state.db"

    run_id = state.record_run(
        db_path,
        started_at="2026-06-21T10:00:00+00:00",
        outcome=state.OUTCOME_FAILED,
        failure_stage=state.FAILURE_STAGE_PREFLIGHT,
        rocmfp4_sha_before="rocmfp4-before-sha",
        rocmfp4_sha_after=None,
    )

    with sqlite3.connect(db_path) as conn:
        row = conn.execute(
            "SELECT outcome, failure_stage, rocmfp4_sha_before, rocmfp4_sha_after "
            "FROM runs WHERE id = ?",
            (run_id,),
        ).fetchone()
    outcome, failure_stage, before_sha, after_sha = row
    assert outcome == "failed"
    assert failure_stage == "preflight"
    assert before_sha == "rocmfp4-before-sha"
    assert after_sha is None


def test_successful_run_records_both_rocmfp4_shas(tmp_path: Path) -> None:
    """A successful Run records both rocmfp4_sha_before and rocmfp4_sha_after."""
    db_path = tmp_path / "state.db"

    run_id = state.record_run(
        db_path,
        started_at="2026-06-21T10:00:00+00:00",
        outcome=state.OUTCOME_SUCCESS,
        rocmfp4_sha_before="rocmfp4-prev",
        rocmfp4_sha_after="rocmfp4-new",
    )

    with sqlite3.connect(db_path) as conn:
        row = conn.execute(
            "SELECT outcome, rocmfp4_sha_before, rocmfp4_sha_after "
            "FROM runs WHERE id = ?",
            (run_id,),
        ).fetchone()
    outcome, before_sha, after_sha = row
    assert outcome == "success"
    assert before_sha == "rocmfp4-prev"
    assert after_sha == "rocmfp4-new"
