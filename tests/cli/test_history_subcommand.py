"""Tests for the slice 012 ``lemonade-updater history`` subcommand.

Drives the CLI via ``CliRunner`` and asserts the table + filters
behave per the spec. We seed state.db directly so we don't have to
go through a full workflow run.
"""

from __future__ import annotations

from pathlib import Path

from click.testing import CliRunner

from lemonade_updater import state
from lemonade_updater.cli import main


def _seed(db_path: Path) -> None:
    state.init_db(db_path)
    # Insert 5 runs across 5 days, mixed outcomes.
    state.record_run(
        db_path,
        started_at="2026-06-10T10:00:00+00:00",
        outcome=state.OUTCOME_SUCCESS,
        upstream_sha_after="aaa1111",
    )
    state.record_run(
        db_path,
        started_at="2026-06-15T10:00:00+00:00",
        outcome=state.OUTCOME_FAILED,
        failure_stage=state.FAILURE_STAGE_GATE_A,
        upstream_sha_after="bbb2222",
    )
    state.record_run(
        db_path,
        started_at="2026-06-17T10:00:00+00:00",
        outcome=state.OUTCOME_SUCCESS,
        upstream_sha_after="ccc3333",
    )
    state.record_run(
        db_path,
        started_at="2026-06-18T10:00:00+00:00",
        outcome=state.OUTCOME_ABORTED,
        failure_stage=state.FAILURE_STAGE_ROLLBACK,
        upstream_sha_after="ddd4444",
    )
    state.record_run(
        db_path,
        started_at="2026-06-19T10:00:00+00:00",
        outcome=state.OUTCOME_SUCCESS,
        upstream_sha_after="eee5555",
    )


def test_history_subcommand_prints_table_default_limit(tmp_path: Path) -> None:
    db_path = tmp_path / "state.db"
    _seed(db_path)
    runner = CliRunner()
    result = runner.invoke(
        main,
        ["history"],
        env={"LEMONADE_UPDATER_DB": str(db_path)},
    )
    assert result.exit_code == 0, result.output
    # Header row.
    assert "outcome" in result.output.lower()
    # 5 seeded runs printed in reverse-chronological order.
    for sha in ("eee5555", "ddd4444", "ccc3333", "bbb2222", "aaa1111"):
        assert sha in result.output, f"missing SHA {sha} in history output:\n{result.output}"


def test_history_subcommand_outcome_filter(tmp_path: Path) -> None:
    db_path = tmp_path / "state.db"
    _seed(db_path)
    runner = CliRunner()
    result = runner.invoke(
        main,
        ["history", "--outcome", "failed"],
        env={"LEMONADE_UPDATER_DB": str(db_path)},
    )
    assert result.exit_code == 0, result.output
    # Only the failed run.
    assert "bbb2222" in result.output
    assert "aaa1111" not in result.output
    assert "ccc3333" not in result.output


def test_history_subcommand_since_filter(tmp_path: Path) -> None:
    db_path = tmp_path / "state.db"
    _seed(db_path)
    runner = CliRunner()
    result = runner.invoke(
        main,
        ["history", "--since", "2026-06-17", "--limit", "20"],
        env={"LEMONADE_UPDATER_DB": str(db_path)},
    )
    assert result.exit_code == 0, result.output
    # 2026-06-17, 2026-06-18, 2026-06-19 (inclusive)
    for sha in ("eee5555", "ddd4444", "ccc3333"):
        assert sha in result.output
    # 2026-06-10 and 2026-06-15 should be excluded.
    assert "aaa1111" not in result.output
    assert "bbb2222" not in result.output


def test_history_subcommand_limit(tmp_path: Path) -> None:
    db_path = tmp_path / "state.db"
    _seed(db_path)
    runner = CliRunner()
    result = runner.invoke(
        main,
        ["history", "--limit", "2"],
        env={"LEMONADE_UPDATER_DB": str(db_path)},
    )
    assert result.exit_code == 0, result.output
    # 2 most recent only.
    assert "eee5555" in result.output
    assert "ddd4444" in result.output
    assert "ccc3333" not in result.output


def test_history_subcommand_outcome_and_since_combine(tmp_path: Path) -> None:
    db_path = tmp_path / "state.db"
    _seed(db_path)
    runner = CliRunner()
    result = runner.invoke(
        main,
        ["history", "--outcome", "success", "--since", "2026-06-17", "--limit", "20"],
        env={"LEMONADE_UPDATER_DB": str(db_path)},
    )
    assert result.exit_code == 0, result.output
    assert "eee5555" in result.output
    assert "ccc3333" in result.output
    # Other outcomes / dates excluded.
    assert "aaa1111" not in result.output
    assert "bbb2222" not in result.output
    assert "ddd4444" not in result.output


def test_history_subcommand_no_runs_prints_friendly(tmp_path: Path) -> None:
    db_path = tmp_path / "state.db"
    state.init_db(db_path)
    runner = CliRunner()
    result = runner.invoke(
        main,
        ["history"],
        env={"LEMONADE_UPDATER_DB": str(db_path)},
    )
    assert result.exit_code == 0, result.output
    assert "no runs" in result.output.lower()


def test_history_subcommand_rejects_invalid_outcome(tmp_path: Path) -> None:
    db_path = tmp_path / "state.db"
    _seed(db_path)
    runner = CliRunner()
    result = runner.invoke(
        main,
        ["history", "--outcome", "bogus"],
        env={"LEMONADE_UPDATER_DB": str(db_path)},
    )
    # Click exits 2 on a bad choice.
    assert result.exit_code != 0
    assert "invalid" in result.output.lower() or "bogus" in result.output.lower()
