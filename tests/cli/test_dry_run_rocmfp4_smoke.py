"""CLI integration tests for slice 017: dry-run --verbose rocmfp4_smoke event.

The ``dry-run --verbose`` JSON-lines output must include a
``rocmfp4_smoke`` event with ``status`` of ``planned`` or
``skipped`` and a human-readable ``reason``. The ``planned`` /
``skipped`` decision is driven by the ``[smoke] rocmfp4_recipe``
key in config.ini.
"""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

from click.testing import CliRunner

from lemonade_updater.cli import main

# ----------------------------------------------------------------------
# Helpers (mirror the slice-006 dry-run conflict-probe pattern)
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
    fork = tmp_path / "fork"
    fork.mkdir()
    _run_git(fork, "init", "--quiet", "--initial-branch=main")
    _run_git(fork, "config", "user.email", "fixture@example.com")
    _run_git(fork, "config", "user.name", "Fork")
    _run_git(fork, "remote", "add", "origin", str(upstream))
    _run_git(fork, "fetch", "--quiet", "origin", "main")
    _run_git(fork, "reset", "--hard", "--quiet", "origin/main")
    return fork


def _write_config_with_smoke(
    tmp_path: Path,
    *,
    repo_path: Path,
    branch: str = "main",
    db_path: Path,
    rocmfp4_recipe: str | None,
) -> Path:
    body = (
        f"[lemonade.repo]\npath = {repo_path}\n"
        f"[lemonade.rebase]\nbranch = {branch}\n"
    )
    if rocmfp4_recipe is not None:
        body += f"[smoke]\nrocmfp4_recipe = {rocmfp4_recipe}\n"
    cfg = tmp_path / "config.ini"
    cfg.write_text(body, encoding="utf-8")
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
# Slice 017: dry-run --verbose emits rocmfp4_smoke event
# ----------------------------------------------------------------------


def test_dry_run_reports_rocmfp4_smoke_skipped_when_no_recipe(tmp_path: Path) -> None:
    """No ``[smoke] rocmfp4_recipe`` -> ``rocmfp4_smoke: skipped``."""
    upstream = _make_fake_upstream(tmp_path)
    fork = _make_fork_pointing_at(tmp_path, upstream)

    db_path = tmp_path / "state.db"
    cfg = _write_config_with_smoke(
        tmp_path,
        repo_path=fork,
        db_path=db_path,
        rocmfp4_recipe=None,
    )

    runner = CliRunner()
    result = runner.invoke(
        main,
        ["--config", str(cfg), "dry-run", "--verbose"],
        env={"LEMONADE_UPDATER_DB": str(db_path)},
    )

    assert result.exit_code == 0, (
        f"dry-run failed (exit {result.exit_code}):\n"
        f"STDOUT:\n{result.output}\nEXC:\n{result.exception!r}"
    )

    events = _jsonl_events(result.output)
    rocmfp4_events = [e for e in events if e.get("event") == "rocmfp4_smoke"]
    assert rocmfp4_events, (
        f"dry-run did not emit event=rocmfp4_smoke; events={events}"
    )

    payload = rocmfp4_events[0]
    assert payload.get("status") == "skipped", (
        f"expected status=skipped when recipe unset, got payload={payload}"
    )
    assert "reason" in payload, f"missing reason field on payload={payload}"


def test_dry_run_reports_rocmfp4_smoke_planned_when_recipe_set(tmp_path: Path) -> None:
    """``[smoke] rocmfp4_recipe = X`` -> ``rocmfp4_smoke: planned``."""
    upstream = _make_fake_upstream(tmp_path)
    fork = _make_fork_pointing_at(tmp_path, upstream)

    db_path = tmp_path / "state.db"
    cfg = _write_config_with_smoke(
        tmp_path,
        repo_path=fork,
        db_path=db_path,
        rocmfp4_recipe="Qwen3.6-27B-ROCmFP4",
    )

    runner = CliRunner()
    result = runner.invoke(
        main,
        ["--config", str(cfg), "dry-run", "--verbose"],
        env={"LEMONADE_UPDATER_DB": str(db_path)},
    )

    assert result.exit_code == 0, (
        f"dry-run failed (exit {result.exit_code}):\n"
        f"STDOUT:\n{result.output}\nEXC:\n{result.exception!r}"
    )

    events = _jsonl_events(result.output)
    rocmfp4_events = [e for e in events if e.get("event") == "rocmfp4_smoke"]
    assert rocmfp4_events, (
        f"dry-run did not emit event=rocmfp4_smoke; events={events}"
    )

    payload = rocmfp4_events[0]
    assert payload.get("status") == "planned", (
        f"expected status=planned when recipe set, got payload={payload}"
    )
    assert payload.get("recipe") == "Qwen3.6-27B-ROCmFP4", (
        f"expected recipe name in payload, got payload={payload}"
    )
    assert "reason" in payload


def test_dry_run_skipped_path_omits_rocmfp4_smoke_event(tmp_path: Path) -> None:
    """When upstream is unchanged, no rocmfp4_smoke event is emitted.

    The upstream-unchanged short-circuit fires BEFORE the rocmfp4_smoke
    planning event. The plan check is only meaningful on a "would run"
    dry-run.
    """
    upstream = _make_fake_upstream(tmp_path)
    fork = _make_fork_pointing_at(tmp_path, upstream)

    db_path = tmp_path / "state.db"
    # Recipe is set, but upstream is unchanged -- the run is skipped
    # upstream-side, so no rocmfp4_smoke plan is emitted.
    cfg = _write_config_with_smoke(
        tmp_path,
        repo_path=fork,
        db_path=db_path,
        rocmfp4_recipe="Qwen3.6-27B-ROCmFP4",
    )

    # Seed state.db with a successful run that recorded the same
    # upstream SHA so the short-circuit fires.
    from lemonade_updater import state

    state.init_db(db_path)
    head = _run_git(fork, "rev-parse", "HEAD").stdout.strip()
    state.record_run(
        db_path,
        started_at="2026-06-21T10:00:00+00:00",
        outcome=state.OUTCOME_SUCCESS,
        upstream_sha_after=head,
    )

    runner = CliRunner()
    result = runner.invoke(
        main,
        ["--config", str(cfg), "dry-run", "--verbose"],
        env={"LEMONADE_UPDATER_DB": str(db_path)},
    )

    assert result.exit_code == 0, result.output

    events = _jsonl_events(result.output)
    rocmfp4_events = [e for e in events if e.get("event") == "rocmfp4_smoke"]
    assert rocmfp4_events == [], (
        f"upstream-unchanged short-circuit should suppress rocmfp4_smoke event; "
        f"got {rocmfp4_events}"
    )
