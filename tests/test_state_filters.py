"""Tests for slice 012 state.py filter parameters on ``list_recent_runs``.

Adds ``outcome`` and ``since`` keyword arguments so the
``lemonade-updater history`` subcommand can narrow the query
without dropping down to raw SQL.
"""

from __future__ import annotations

from pathlib import Path

from lemonade_updater import state


def _seed(db_path: Path) -> None:
    state.record_run(
        db_path,
        started_at="2026-06-10T10:00:00+00:00",
        outcome=state.OUTCOME_SUCCESS,
        upstream_sha_after="sha-1",
    )
    state.record_run(
        db_path,
        started_at="2026-06-15T10:00:00+00:00",
        outcome=state.OUTCOME_FAILED,
        failure_stage=state.FAILURE_STAGE_GATE_A,
        upstream_sha_after="sha-2",
    )
    state.record_run(
        db_path,
        started_at="2026-06-18T10:00:00+00:00",
        outcome=state.OUTCOME_SUCCESS,
        upstream_sha_after="sha-3",
    )
    state.record_run(
        db_path,
        started_at="2026-06-19T10:00:00+00:00",
        outcome=state.OUTCOME_ABORTED,
        upstream_sha_after="sha-4",
    )


def test_list_recent_runs_outcome_filter_returns_only_failed(tmp_path: Path) -> None:
    db_path = tmp_path / "state.db"
    _seed(db_path)

    rows = state.list_recent_runs(db_path, limit=10, outcome=state.OUTCOME_FAILED)
    assert [r["id"] for r in rows] == [2]
    assert rows[0]["outcome"] == "failed"


def test_list_recent_runs_outcome_filter_returns_only_success(tmp_path: Path) -> None:
    db_path = tmp_path / "state.db"
    _seed(db_path)

    rows = state.list_recent_runs(db_path, limit=10, outcome=state.OUTCOME_SUCCESS)
    assert [r["id"] for r in rows] == [3, 1]
    assert all(r["outcome"] == "success" for r in rows)


def test_list_recent_runs_since_filter_returns_rows_on_or_after_date(tmp_path: Path) -> None:
    db_path = tmp_path / "state.db"
    _seed(db_path)

    rows = state.list_recent_runs(db_path, limit=10, since="2026-06-15")
    # 2026-06-15, 2026-06-18, 2026-06-19 (inclusive lower bound)
    assert [r["id"] for r in rows] == [4, 3, 2]


def test_list_recent_runs_outcome_and_since_combine(tmp_path: Path) -> None:
    db_path = tmp_path / "state.db"
    _seed(db_path)

    rows = state.list_recent_runs(
        db_path,
        limit=10,
        outcome=state.OUTCOME_SUCCESS,
        since="2026-06-15",
    )
    assert [r["id"] for r in rows] == [3]
    assert rows[0]["outcome"] == "success"
