"""CLI integration tests for slice 006: dry-run's conflict probe.

These tests build a fake upstream + fork with planted conflicts, then
drive the real ``lemonade-updater`` CLI through Click's CliRunner.
State is isolated to ``tmp_path``; no network access.

Slice 006 extends the ``dry-run`` subcommand to:

- report ``event=dry_run`` (already present in slice 004),
- include ``would_rebase=true/false`` (true if upstream has moved),
- include ``would_conflict=true/false`` (true if a no-commit rebase
  probe against the new upstream SHA would pause with conflicts).

For this slice the dry-run must NOT modify fork state (the probe is
followed by ``git rebase --abort``).
"""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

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
    cfg = tmp_path / "config.ini"
    cfg.write_text(
        f"[lemonade.repo]\npath = {repo_path}\n[lemonade.rebase]\nbranch = {branch}\n",
        encoding="utf-8",
    )
    return cfg


def _jsonl_events(stdout: str) -> list[dict[str, object]]:
    events: list[dict[str, object]] = []
    for line in stdout.splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            events.append(json.loads(line))
        except json.JSONDecodeError:
            continue
    return events


# ----------------------------------------------------------------------
# dry-run with conflict probe (slice 006)
# ----------------------------------------------------------------------


def test_dry_run_reports_would_conflict(tmp_path: Path) -> None:
    """``dry-run`` against a planted-conflict fork reports would_conflict=true.

    Acceptance criterion from the slice-006 spec.
    """
    upstream = _make_fake_upstream(tmp_path)
    fork = _make_fork_pointing_at(tmp_path, upstream)

    # Plant a fork-side change on Dockerfile that upstream will also edit.
    (fork / "Dockerfile").write_text(
        "FROM ubuntu:22.04  # fork-custom-textual-overlap\nRUN apt-get update\n",
        encoding="utf-8",
    )
    _run_git(fork, "add", "-A")
    _run_git(fork, "commit", "--quiet", "-m", "fork: edit Dockerfile")

    # Advance upstream with a conflicting edit on the same line.
    (upstream / "Dockerfile").write_text(
        "FROM ubuntu:24.04\nRUN apt-get update\n", encoding="utf-8"
    )
    _run_git(upstream, "add", "-A")
    _run_git(upstream, "commit", "--quiet", "-m", "upstream: bump base image")

    head_before_probe = _run_git(fork, "rev-parse", "HEAD").stdout.strip()

    db_path = tmp_path / "state.db"
    cfg = _write_config(tmp_path, repo_path=fork, db_path=db_path)

    runner = CliRunner()
    result = runner.invoke(
        main,
        ["--config", str(cfg), "dry-run", "--verbose"],
        env={"LEMONADE_UPDATER_DB": str(db_path)},
    )

    # The dry-run must succeed (read-only).
    assert result.exit_code == 0, (
        f"dry-run failed (exit {result.exit_code}):\n"
        f"STDOUT:\n{result.output}\nEXC:\n{result.exception!r}"
    )

    events = _jsonl_events(result.output)
    dry_events = [e for e in events if e.get("event") == "dry_run"]
    assert dry_events, f"dry-run did not emit event=dry_run; events={events}"

    # The dry-run event must carry would_rebase and would_conflict fields.
    payload = dry_events[0]
    assert payload.get("would_rebase") is True, (
        f"dry-run should report would_rebase=true when upstream moved; " f"payload={payload}"
    )
    assert payload.get("would_conflict") is True, (
        f"dry-run should report would_conflict=true for planted conflict; " f"payload={payload}"
    )

    # State was not modified by the probe.
    head_after_probe = _run_git(fork, "rev-parse", "HEAD").stdout.strip()
    assert head_after_probe == head_before_probe, (
        f"dry-run left fork HEAD changed: before={head_before_probe} " f"after={head_after_probe}"
    )

    # No state.db row was written.
    import sqlite3

    with sqlite3.connect(db_path) as conn:
        n = conn.execute("SELECT count(*) FROM runs").fetchone()[0]
    assert n == 0


def test_dry_run_reports_would_rebase_false_when_fork_aligned(tmp_path: Path) -> None:
    """``dry-run`` on a fork whose HEAD already equals upstream reports would_rebase=false.

    With no prior state.db entry, ``last_successful`` is None and the
    short-circuit does NOT fire. The rebase probe then runs and
    correctly reports "Current branch ... is up to date.", so
    would_rebase=false and would_conflict=false.
    """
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
    events = _jsonl_events(result.output)
    dry = [e for e in events if e.get("event") == "dry_run"]
    assert dry, f"no dry_run event; events={events}"
    assert dry[0].get("would_rebase") is False, (
        f"dry-run should report would_rebase=false when fork HEAD already "
        f"matches upstream; payload={dry[0]}"
    )
    assert dry[0].get("would_conflict") is False
