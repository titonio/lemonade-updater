"""Foundation tests for slice 002: CLI, config, log, state, errors.

These tests exercise behavior through public interfaces only.
"""

from __future__ import annotations

import json
import sqlite3
from datetime import datetime
from pathlib import Path

import pytest
from click.testing import CliRunner

from lemonade_updater import errors, log, state
from lemonade_updater.cli import main
from lemonade_updater.config import Config, load_config

# ---------------------------------------------------------------------------
# errors.py — typed exceptions
# ---------------------------------------------------------------------------


def test_errors_are_typed_and_carry_context() -> None:
    """Each error type is a distinct Exception subclass with the expected context."""
    assert issubclass(errors.ConfigError, Exception)
    assert issubclass(errors.GitError, Exception)
    assert issubclass(errors.BudgetExhausted, Exception)
    assert issubclass(errors.GateFailed, Exception)
    assert issubclass(errors.RollbackFailed, Exception)

    gate = errors.GateFailed(stage="A")
    assert gate.stage == "A"
    assert "A" in str(gate)

    with pytest.raises(errors.GateFailed):
        raise errors.GateFailed(stage="C")


# ---------------------------------------------------------------------------
# CLI: --version
# ---------------------------------------------------------------------------


def test_cli_version_prints_version_string() -> None:
    """`lemonade-updater --version` prints the package version.

    This is the smoke test that proves Click is wired up and the
    version is read from pyproject.toml.
    """
    runner = CliRunner()
    result = runner.invoke(main, ["--version"])

    assert result.exit_code == 0, result.output
    assert result.output.strip() == "lemonade-updater 0.1.0"


# ---------------------------------------------------------------------------
# config.ini loader
# ---------------------------------------------------------------------------


def test_load_config_happy_path(tmp_path: Path) -> None:
    """load_config reads lemonade.repo.path and lemonade.rebase.branch."""
    cfg_file = tmp_path / "config.ini"
    cfg_file.write_text(
        "[lemonade]\n"
        "[lemonade.repo]\n"
        "path = /tmp/lemonade-fork\n"
        "[lemonade.rebase]\n"
        "branch = main\n",
        encoding="utf-8",
    )

    config = load_config(cfg_file)

    assert isinstance(config, Config)
    assert config.lemonade_repo_path == Path("/tmp/lemonade-fork")
    assert config.lemonade_rebase_branch == "main"


def test_load_config_missing_branch_fails_loud(tmp_path: Path) -> None:
    """A missing required key raises ConfigError, not a silent default."""
    cfg_file = tmp_path / "config.ini"
    cfg_file.write_text(
        "[lemonade.repo]\npath = /tmp/lemonade-fork\n",
        encoding="utf-8",
    )

    with pytest.raises(errors.ConfigError):
        load_config(cfg_file)


def test_load_config_missing_file_raises(tmp_path: Path) -> None:
    """A non-existent config.ini raises ConfigError."""
    with pytest.raises(errors.ConfigError):
        load_config(tmp_path / "nope.ini")


# ---------------------------------------------------------------------------
# log.py — JSON-lines logger
# ---------------------------------------------------------------------------


def test_log_emit_writes_valid_json_line(capsys: pytest.CaptureFixture[str]) -> None:
    """log.emit() writes one JSON object per line with ts/level/event + kwargs."""
    log.emit("rebase_started", level="info", upstream_sha="deadbeef")

    captured = capsys.readouterr()
    assert captured.err == ""
    lines = [ln for ln in captured.out.splitlines() if ln]
    assert len(lines) == 1

    payload = json.loads(lines[0])
    assert payload["level"] == "info"
    assert payload["event"] == "rebase_started"
    assert payload["upstream_sha"] == "deadbeef"
    # ts must be ISO-8601 (parses and has timezone)
    datetime.fromisoformat(payload["ts"])


# ---------------------------------------------------------------------------
# state.py — SQLite schema + atomic row write
# ---------------------------------------------------------------------------


def _expected_columns() -> set[str]:
    return {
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
    }


def test_init_db_creates_runs_table(tmp_path: Path) -> None:
    """init_db() creates the runs table with the PRD schema."""
    db_path = tmp_path / "state.db"

    state.init_db(db_path)

    with sqlite3.connect(db_path) as conn:
        cols = {row[1] for row in conn.execute("PRAGMA table_info(runs)").fetchall()}
    assert _expected_columns().issubset(cols)


def test_init_db_is_idempotent(tmp_path: Path) -> None:
    """Calling init_db() twice does not raise or duplicate the schema."""
    db_path = tmp_path / "state.db"

    state.init_db(db_path)
    state.init_db(db_path)  # must not raise

    with sqlite3.connect(db_path) as conn:
        count = conn.execute(
            "SELECT count(*) FROM sqlite_master WHERE type='table' AND name='runs'"
        ).fetchone()[0]
    assert count == 1


def test_record_run_writes_row_atomically(tmp_path: Path) -> None:
    """record_run() inserts one row with all metrics and returns its id."""
    db_path = tmp_path / "state.db"

    run_id = state.record_run(
        db_path,
        started_at="2026-06-20T12:00:00+00:00",
        outcome=state.OUTCOME_SUCCESS,
        finished_at="2026-06-20T12:05:30+00:00",
        upstream_sha_before="aaa111",
        upstream_sha_after="bbb222",
        image_sha_before="img-prev",
        image_sha_after="img-new",
        rebase_commits=7,
        conflicts_total=2,
        conflicts_resolved_by_llm=2,
        llm_calls=11,
        notes="smoke test pass",
    )

    assert run_id == 1

    with sqlite3.connect(db_path) as conn:
        row = conn.execute(
            """
            SELECT started_at, outcome, upstream_sha_before, upstream_sha_after,
                   image_sha_after, rebase_commits, conflicts_total,
                   conflicts_resolved_by_llm, llm_calls, notes
            FROM runs WHERE id = ?
            """,
            (run_id,),
        ).fetchone()

    assert row is not None
    (
        started,
        outcome,
        up_before,
        up_after,
        img_after,
        n_commits,
        n_conf,
        n_resolved,
        n_llm,
        notes,
    ) = row
    assert started == "2026-06-20T12:00:00+00:00"
    assert outcome == "success"
    assert up_before == "aaa111"
    assert up_after == "bbb222"
    assert img_after == "img-new"
    assert n_commits == 7
    assert n_conf == 2
    assert n_resolved == 2
    assert n_llm == 11
    assert notes == "smoke test pass"


def test_record_run_atomic_on_bad_input(tmp_path: Path) -> None:
    """A bad outcome value is rejected without leaving a half-written row."""
    db_path = tmp_path / "state.db"
    state.init_db(db_path)

    # outcome has a NOT NULL constraint and is bound via a parameter;
    # this still must commit or fail atomically — passing an obviously
    # invalid value should not silently leave a row behind.
    with pytest.raises(sqlite3.IntegrityError):
        state.record_run(
            db_path,
            started_at="2026-06-20T12:00:00+00:00",
            outcome=None,  # type: ignore[arg-type]
        )

    with sqlite3.connect(db_path) as conn:
        n = conn.execute("SELECT count(*) FROM runs").fetchone()[0]
    assert n == 0
