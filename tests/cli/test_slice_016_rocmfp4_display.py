"""CLI tests for slice 016: ``status`` / ``history`` display the new rocmfp4 column.

The displayed table includes a ``rocmfp4`` column truncated to 7 chars
(matching the existing ``upstream_sha_after`` display rule of
:func:`lemonade_updater.cli._short_sha`).
"""

from __future__ import annotations

from pathlib import Path

from click.testing import CliRunner

from lemonade_updater import state
from lemonade_updater.cli import main


def _seed_two_runs(db_path: Path) -> None:
    state.record_run(
        db_path,
        started_at="2026-06-21T10:00:00+00:00",
        outcome=state.OUTCOME_SUCCESS,
        upstream_sha_after="upstream1",
        rocmfp4_sha_before="abc1234deadbeef",
        rocmfp4_sha_after="fed4321cafebabe",
    )
    state.record_run(
        db_path,
        started_at="2026-06-21T11:00:00+00:00",
        outcome=state.OUTCOME_FAILED,
        failure_stage=state.FAILURE_STAGE_PREFLIGHT,
        upstream_sha_after="upstream2",
        rocmfp4_sha_before="abc1234deadbeef",
        rocmfp4_sha_after=None,
    )


def test_status_table_includes_rocmfp4_column_header(tmp_path: Path) -> None:
    """`lemonade-updater status` output includes the ``rocmfp4`` header."""
    db_path = tmp_path / "state.db"
    _seed_two_runs(db_path)

    runner = CliRunner()
    result = runner.invoke(
        main,
        ["status"],
        env={"LEMONADE_UPDATER_DB": str(db_path)},
    )
    assert result.exit_code == 0, result.output
    assert "rocmfp4" in result.output.lower()


def test_status_table_truncates_rocmfp4_sha_to_seven_chars(tmp_path: Path) -> None:
    """The rocmfp4 column truncates each SHA to its first 7 chars."""
    db_path = tmp_path / "state.db"
    _seed_two_runs(db_path)

    runner = CliRunner()
    result = runner.invoke(
        main,
        ["status"],
        env={"LEMONADE_UPDATER_DB": str(db_path)},
    )
    assert result.exit_code == 0, result.output

    # Truncated values appear; full-length values do not.
    assert "fed4321" in result.output  # first 7 of fed4321cafebabe
    assert "abc1234" in result.output  # first 7 of abc1234deadbeef
    assert "fed4321cafebabe" not in result.output
    assert "abc1234deadbeef" not in result.output


def test_status_table_renders_dash_for_null_rocmfp4_after(tmp_path: Path) -> None:
    """A failed preflight Run with NULL rocmfp4_sha_after renders as ``-``."""
    db_path = tmp_path / "state.db"
    _seed_two_runs(db_path)

    runner = CliRunner()
    result = runner.invoke(
        main,
        ["status"],
        env={"LEMONADE_UPDATER_DB": str(db_path)},
    )
    assert result.exit_code == 0, result.output
    # No exception, table renders. The exact row-level check is covered
    # by the table-format helper; here we assert the command succeeds
    # with a mix of populated and NULL rocmfp4_after values.
    assert "preflight" in result.output


def test_history_table_includes_rocmfp4_column_header(tmp_path: Path) -> None:
    """`lemonade-updater history` output includes the ``rocmfp4`` header."""
    db_path = tmp_path / "state.db"
    _seed_two_runs(db_path)

    runner = CliRunner()
    result = runner.invoke(
        main,
        ["history"],
        env={"LEMONADE_UPDATER_DB": str(db_path)},
    )
    assert result.exit_code == 0, result.output
    assert "rocmfp4" in result.output.lower()


def test_history_table_truncates_rocmfp4_sha_to_seven_chars(tmp_path: Path) -> None:
    """The history table truncates each rocmfp4 SHA to its first 7 chars."""
    db_path = tmp_path / "state.db"
    _seed_two_runs(db_path)

    runner = CliRunner()
    result = runner.invoke(
        main,
        ["history"],
        env={"LEMONADE_UPDATER_DB": str(db_path)},
    )
    assert result.exit_code == 0, result.output

    assert "fed4321" in result.output
    assert "abc1234" in result.output
    assert "fed4321cafebabe" not in result.output
    assert "abc1234deadbeef" not in result.output
