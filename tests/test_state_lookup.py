"""Tests for state.lookup helpers added in slice 004.

The slice-004 short-circuit needs to ask: "what was the upstream SHA
the last time a successful Run completed?" These tests pin the
contract of that lookup.
"""

from __future__ import annotations

from pathlib import Path

from lemonade_updater import state


def test_get_last_successful_upstream_sha_returns_none_when_no_runs(tmp_path: Path) -> None:
    db_path = tmp_path / "state.db"
    state.init_db(db_path)

    assert state.get_last_successful_upstream_sha(db_path) is None


def test_get_last_successful_upstream_sha_returns_latest_success(tmp_path: Path) -> None:
    db_path = tmp_path / "state.db"

    state.record_run(
        db_path,
        started_at="2026-06-20T10:00:00+00:00",
        outcome=state.OUTCOME_SUCCESS,
        upstream_sha_after="sha-old-success",
    )
    state.record_run(
        db_path,
        started_at="2026-06-20T11:00:00+00:00",
        outcome=state.OUTCOME_FAILED,
        upstream_sha_after="sha-failed",
    )
    state.record_run(
        db_path,
        started_at="2026-06-20T12:00:00+00:00",
        outcome=state.OUTCOME_SUCCESS,
        upstream_sha_after="sha-new-success",
    )

    assert state.get_last_successful_upstream_sha(db_path) == "sha-new-success"


def test_get_last_successful_upstream_sha_ignores_failed_and_aborted(tmp_path: Path) -> None:
    db_path = tmp_path / "state.db"

    state.record_run(
        db_path,
        started_at="2026-06-20T10:00:00+00:00",
        outcome=state.OUTCOME_SUCCESS,
        upstream_sha_after="only-success",
    )
    state.record_run(
        db_path,
        started_at="2026-06-20T11:00:00+00:00",
        outcome=state.OUTCOME_FAILED,
        upstream_sha_after="should-be-ignored",
    )
    state.record_run(
        db_path,
        started_at="2026-06-20T12:00:00+00:00",
        outcome=state.OUTCOME_ABORTED,
        upstream_sha_after="also-ignored",
    )

    assert state.get_last_successful_upstream_sha(db_path) == "only-success"
