"""CLI integration tests for slice 004: run / status / dry-run subcommands.

These tests build a tiny fake upstream repo and a fork repo that points
at it, then drive the real `lemonade-updater` CLI through Click's
CliRunner. State is isolated to ``tmp_path``; no network access.

Slice 009 adds Gate B (docker build + binary sanity + tag + prune) to
the orchestrator, which means every `run` test must mock the docker
CLI so the suite passes on hosts without docker. We do that by patching
``subprocess.run`` with ``_mock_docker_subprocess``.
"""

from __future__ import annotations

import json
import sqlite3
import subprocess
from pathlib import Path
from typing import Any, cast
from unittest.mock import patch

from click.testing import CliRunner

from lemonade_updater.cli import main

# ----------------------------------------------------------------------
# Helpers
# ----------------------------------------------------------------------


def _run_git(cwd: Path, *args: str, check: bool = True) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", *args],
        cwd=cwd,
        capture_output=True,
        text=True,
        check=check,
    )


def _fake_completed(
    returncode: int = 0, stdout: str = "", stderr: str = ""
) -> subprocess.CompletedProcess[str]:
    """Build a CompletedProcess-like object as subprocess.run would return."""
    return subprocess.CompletedProcess(args=[], returncode=returncode, stdout=stdout, stderr=stderr)


_fake_completed_count = 0
_real_subprocess_run = subprocess.run


def _mock_docker_subprocess(
    cmd: list[str], *args: Any, **kwargs: Any
) -> subprocess.CompletedProcess[str]:
    """Mock docker subcommands for tests that don't gate on DOCKER_TESTS.

    Lets real ``git`` calls through (via the captured ``_real_subprocess_run``);
    stubs ``docker build`` / ``run`` / ``inspect`` / ``tag`` / ``images`` /
    ``rmi`` so the orchestrator can complete Gate B without an actual docker
    daemon.
    """
    if cmd[:1] != ["docker"]:
        return cast(
            subprocess.CompletedProcess[str],
            _real_subprocess_run(cmd, *args, **kwargs),  # noqa: S603 -- controlled passthrough
        )
    if cmd[1] == "build":
        return _fake_completed(returncode=0, stdout="mocking docker build\n", stderr="")
    if cmd[1] == "compose":
        return _fake_completed(returncode=0)
    if cmd[1] == "run":
        return _fake_completed(returncode=0, stdout="lemond --help\n", stderr="")
    if cmd[1] == "inspect":
        return _fake_completed(returncode=0, stdout="sha256:deadbeefcafe\n", stderr="")
    if cmd[1] == "tag":
        return _fake_completed(returncode=0)
    if cmd[1] == "images":
        return _fake_completed(returncode=0, stdout="")
    if cmd[1] == "rmi":
        return _fake_completed(returncode=0)
    return _fake_completed(returncode=1, stderr=f"unexpected docker cmd: {cmd}")


# Silence pyright unused-Any warning.
_ = cast


def _make_fake_upstream(tmp_path: Path) -> Path:
    """Tiny lemonade-shaped upstream with build files the agent can see."""
    upstream = tmp_path / "upstream"
    upstream.mkdir()
    _run_git(upstream, "init", "--quiet", "--initial-branch=main")
    _run_git(upstream, "config", "user.email", "fixture@example.com")
    _run_git(upstream, "config", "user.name", "Fixture")
    (upstream / "Dockerfile").write_text(
        "FROM ubuntu:22.04\nRUN apt-get update\n", encoding="utf-8"
    )
    (upstream / "CMakeLists.txt").write_text(
        "cmake_minimum_required(VERSION 3.20)\nproject(lemonade LANGUAGES CXX)\n",
        encoding="utf-8",
    )
    (upstream / "setup.sh").write_text("#!/usr/bin/env bash\nset -euo pipefail\n", encoding="utf-8")
    _run_git(upstream, "add", "-A")
    _run_git(upstream, "commit", "--quiet", "-m", "initial upstream snapshot")
    return upstream


def _make_fork_pointing_at(tmp_path: Path, upstream: Path) -> Path:
    """Fork repo whose ``origin`` points at the fake upstream bare repo."""
    fork = tmp_path / "fork"
    fork.mkdir()
    _run_git(fork, "init", "--quiet", "--initial-branch=main")
    _run_git(fork, "config", "user.email", "fixture@example.com")
    _run_git(fork, "config", "user.name", "Fork")
    _run_git(fork, "remote", "add", "origin", str(upstream))
    _run_git(fork, "fetch", "--quiet", "origin", "main")
    _run_git(fork, "reset", "--hard", "--quiet", "origin/main")
    return fork


def _write_config(
    tmp_path: Path,
    *,
    repo_path: Path,
    branch: str = "main",
    db_path: Path,
) -> Path:
    """Write a config.ini pointing at the given fork + db path."""
    cfg = tmp_path / "config.ini"
    cfg.write_text(
        f"[lemonade.repo]\npath = {repo_path}\n[lemonade.rebase]\nbranch = {branch}\n",
        encoding="utf-8",
    )
    return cfg


def _jsonl_events(stdout: str) -> list[dict[str, object]]:
    """Parse stdout as one JSON object per line, ignoring blanks."""
    events: list[dict[str, object]] = []
    for line in stdout.splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            events.append(json.loads(line))
        except json.JSONDecodeError:
            # status table rows are not JSON; ignore.
            continue
    return events


# ----------------------------------------------------------------------
# `run` subcommand
# ----------------------------------------------------------------------


def test_run_writes_state_row_on_first_invocation(tmp_path: Path) -> None:
    """First `run` with no prior state writes one row to state.db."""
    upstream = _make_fake_upstream(tmp_path)
    fork = _make_fork_pointing_at(tmp_path, upstream)
    db_path = tmp_path / "state.db"
    cfg = _write_config(tmp_path, repo_path=fork, db_path=db_path)

    runner = CliRunner()
    with patch("subprocess.run", side_effect=_mock_docker_subprocess):
        result = runner.invoke(
            main,
            ["--config", str(cfg), "run"],
            env={"LEMONADE_UPDATER_DB": str(db_path)},
        )

    assert result.exit_code == 0, (
        f"run failed (exit {result.exit_code}):\n"
        f"STDOUT:\n{result.output}\nEXC:\n{result.exception!r}"
    )

    # A row was written.
    with sqlite3.connect(db_path) as conn:
        rows = conn.execute(
            "SELECT outcome, upstream_sha_before, upstream_sha_after FROM runs ORDER BY id ASC"
        ).fetchall()
    assert len(rows) == 1
    outcome, up_before, up_after = rows[0]
    assert outcome == "success"
    assert up_after  # the upstream SHA was recorded
    assert up_before == up_after  # first run: SHA is unchanged before/after

    # The run emitted at least one JSON-lines event.
    events = _jsonl_events(result.output)
    assert events, f"no JSON-lines events emitted; output was:\n{result.output}"
    event_names = {e["event"] for e in events}
    # First invocation must NOT be skipped (nothing to skip from).
    assert "skipped" not in event_names, f"first run emitted a `skipped` event; events={events}"


def test_unchanged_upstream_exits_0(tmp_path: Path) -> None:
    """Second consecutive `run` with no upstream change logs event=skipped."""
    upstream = _make_fake_upstream(tmp_path)
    fork = _make_fork_pointing_at(tmp_path, upstream)
    db_path = tmp_path / "state.db"
    cfg = _write_config(tmp_path, repo_path=fork, db_path=db_path)

    runner = CliRunner()

    # First run: produces event=executed (or similar non-skipped event)
    with patch("subprocess.run", side_effect=_mock_docker_subprocess):
        first = runner.invoke(
            main,
            ["--config", str(cfg), "run"],
            env={"LEMONADE_UPDATER_DB": str(db_path)},
        )
    assert first.exit_code == 0, first.output
    first_events = _jsonl_events(first.output)
    assert "skipped" not in {e["event"] for e in first_events}

    # Second run with no upstream change: should short-circuit.
    second = runner.invoke(
        main,
        ["--config", str(cfg), "run"],
        env={"LEMONADE_UPDATER_DB": str(db_path)},
    )
    assert second.exit_code == 0, second.output

    events = _jsonl_events(second.output)
    skip_events = [e for e in events if e["event"] == "skipped"]
    assert skip_events, (
        f"second run did not emit event=skipped; output:\n{second.output}\nevents: {events}"
    )
    # Per the spec, skipped carries reason=upstream_unchanged.
    assert skip_events[0].get("reason") == "upstream_unchanged"

    # No new row was written by the second (skipped) run.
    with sqlite3.connect(db_path) as conn:
        n = conn.execute("SELECT count(*) FROM runs").fetchone()[0]
    assert n == 1, f"skipped run should not write a row; have {n} rows"


def test_run_records_state_when_upstream_advances(tmp_path: Path) -> None:
    """When upstream moves, the next `run` records a new row with the new SHA."""
    upstream = _make_fake_upstream(tmp_path)
    fork = _make_fork_pointing_at(tmp_path, upstream)
    db_path = tmp_path / "state.db"
    cfg = _write_config(tmp_path, repo_path=fork, db_path=db_path)

    runner = CliRunner()

    # First run.
    with patch("subprocess.run", side_effect=_mock_docker_subprocess):
        r1 = runner.invoke(
            main,
            ["--config", str(cfg), "run"],
            env={"LEMONADE_UPDATER_DB": str(db_path)},
        )
    assert r1.exit_code == 0, r1.output

    # Advance upstream.
    (upstream / "Dockerfile").write_text(
        "FROM ubuntu:24.04\nRUN apt-get update\n", encoding="utf-8"
    )
    _run_git(upstream, "add", "-A")
    _run_git(upstream, "commit", "--quiet", "-m", "bump base image")

    # Second run: upstream has moved; should NOT short-circuit.
    with patch("subprocess.run", side_effect=_mock_docker_subprocess):
        r2 = runner.invoke(
            main,
            ["--config", str(cfg), "run"],
            env={"LEMONADE_UPDATER_DB": str(db_path)},
        )
    assert r2.exit_code == 0, r2.output
    events = _jsonl_events(r2.output)
    assert "skipped" not in {e["event"] for e in events}, (
        f"second run short-circuited despite upstream movement; events={events}"
    )

    # Now two rows exist.
    with sqlite3.connect(db_path) as conn:
        n = conn.execute("SELECT count(*) FROM runs").fetchone()[0]
    assert n == 2


# ----------------------------------------------------------------------
# `status` subcommand
# ----------------------------------------------------------------------


def test_status_prints_recent_runs(tmp_path: Path) -> None:
    """`status` prints a human-readable table containing the most recent run."""
    upstream = _make_fake_upstream(tmp_path)
    fork = _make_fork_pointing_at(tmp_path, upstream)
    db_path = tmp_path / "state.db"
    cfg = _write_config(tmp_path, repo_path=fork, db_path=db_path)

    runner = CliRunner()

    # Seed one run.
    with patch("subprocess.run", side_effect=_mock_docker_subprocess):
        r1 = runner.invoke(
            main,
            ["--config", str(cfg), "run"],
            env={"LEMONADE_UPDATER_DB": str(db_path)},
        )
    assert r1.exit_code == 0, r1.output

    # Fetch the row's SHA so we can assert the table mentions it.
    with sqlite3.connect(db_path) as conn:
        sha = conn.execute(
            "SELECT upstream_sha_after FROM runs ORDER BY id DESC LIMIT 1"
        ).fetchone()[0]

    # `status` output.
    result = runner.invoke(
        main,
        ["--config", str(cfg), "status"],
        env={"LEMONADE_UPDATER_DB": str(db_path)},
    )
    assert result.exit_code == 0, result.output

    # Table mentions the SHA (short form is fine) and outcome.
    short_sha = sha[:7]
    assert short_sha in result.output or sha in result.output, (
        f"status output did not mention upstream SHA {sha!r}:\n{result.output}"
    )
    # Header row should be present.
    assert "outcome" in result.output.lower(), (
        f"status output missing 'outcome' header:\n{result.output}"
    )


# ----------------------------------------------------------------------
# `dry-run` subcommand
# ----------------------------------------------------------------------


def test_dry_run_exits_zero_and_writes_no_state(tmp_path: Path) -> None:
    """`dry-run` logs event=dry_run and writes no row to state.db."""
    upstream = _make_fake_upstream(tmp_path)
    fork = _make_fork_pointing_at(tmp_path, upstream)
    db_path = tmp_path / "state.db"
    cfg = _write_config(tmp_path, repo_path=fork, db_path=db_path)

    runner = CliRunner()
    result = runner.invoke(
        main,
        ["--config", str(cfg), "dry-run"],
        env={"LEMONADE_UPDATER_DB": str(db_path)},
    )
    assert result.exit_code == 0, result.output

    events = _jsonl_events(result.output)
    assert any(e["event"] == "dry_run" for e in events), (
        f"dry-run did not emit event=dry_run; events={events}"
    )

    # No state.db row was written.
    with sqlite3.connect(db_path) as conn:
        n = conn.execute("SELECT count(*) FROM runs").fetchone()[0]
    assert n == 0, f"dry-run wrote {n} row(s); should write none"


def test_dry_run_does_not_short_circuit_real_run(tmp_path: Path) -> None:
    """A dry-run does not advance the short-circuit state."""
    upstream = _make_fake_upstream(tmp_path)
    fork = _make_fork_pointing_at(tmp_path, upstream)
    db_path = tmp_path / "state.db"
    cfg = _write_config(tmp_path, repo_path=fork, db_path=db_path)

    runner = CliRunner()

    # dry-run once (no state before).
    dr = runner.invoke(
        main,
        ["--config", str(cfg), "dry-run"],
        env={"LEMONADE_UPDATER_DB": str(db_path)},
    )
    assert dr.exit_code == 0, dr.output

    # A real `run` should still execute (not short-circuit) because dry-run
    # didn't record a successful run.
    with patch("subprocess.run", side_effect=_mock_docker_subprocess):
        r = runner.invoke(
            main,
            ["--config", str(cfg), "run"],
            env={"LEMONADE_UPDATER_DB": str(db_path)},
        )
    assert r.exit_code == 0, r.output
    events = _jsonl_events(r.output)
    assert "skipped" not in {e["event"] for e in events}, (
        f"real run after dry-run short-circuited; events={events}"
    )


def test_dry_run_verbose_prints_would_plan(tmp_path: Path) -> None:
    """`dry-run --verbose` prints a 'would' plan in addition to the JSON event."""
    upstream = _make_fake_upstream(tmp_path)
    fork = _make_fork_pointing_at(tmp_path, upstream)
    db_path = tmp_path / "state.db"
    cfg = _write_config(tmp_path, repo_path=fork, db_path=db_path)

    runner = CliRunner()
    result = runner.invoke(
        main,
        ["--config", str(cfg), "dry-run", "--verbose"],
        env={"LEMONADE_UPDATER_DB": str(db_path)},
    )
    assert result.exit_code == 0, result.output

    # Must contain a human-readable plan.
    assert "would" in result.output.lower(), (
        f"--verbose output missing 'would' plan; output:\n{result.output}"
    )
    # Should NOT write a state row.
    with sqlite3.connect(db_path) as conn:
        n = conn.execute("SELECT count(*) FROM runs").fetchone()[0]
    assert n == 0
