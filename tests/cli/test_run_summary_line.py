"""Slice 012: every run log starts with the operator-facing summary line.

The orchestrator must write a single human-readable line at the TOP
of every run log, BEFORE any JSON events. The format is::

    YYYY-MM-DD HH:MM:SS run_id=N outcome=<...> stage=<...> upstream=<...> image=<...> duration=<...>

These tests exercise the contract through the CLI seam and assert
the first non-empty line of stdout is the summary line.
"""

from __future__ import annotations

import re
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
    return subprocess.CompletedProcess(args=[], returncode=returncode, stdout=stdout, stderr=stderr)


def _make_bare_upstream(tmp_path: Path) -> Path:
    bare = tmp_path / "upstream.git"
    bare.mkdir()
    _run_git(bare, "init", "--quiet", "--bare", "--initial-branch=main")
    return bare


def _seed_upstream(bare: Path, files: dict[str, str]) -> str:
    work = bare.parent / "_upstream_work"
    work.mkdir(exist_ok=True)
    _run_git(work, "init", "--quiet", "--initial-branch=main")
    _run_git(work, "config", "user.email", "fixture@example.com")
    _run_git(work, "config", "user.name", "Fixture")
    _run_git(work, "remote", "add", "origin", str(bare))
    for name, content in files.items():
        (work / name).write_text(content, encoding="utf-8")
    _run_git(work, "add", "-A")
    _run_git(work, "commit", "--quiet", "-m", "initial upstream")
    _run_git(work, "push", "--quiet", "origin", "main")
    return _run_git(work, "rev-parse", "HEAD").stdout.strip()


def _make_fork(tmp_path: Path, bare: Path, branch: str = "lemonade-fork") -> Path:
    fork = tmp_path / "fork"
    _run_git(tmp_path, "clone", "--quiet", str(bare), str(fork))
    _run_git(fork, "config", "user.email", "fixture@example.com")
    _run_git(fork, "config", "user.name", "Fork")
    _run_git(fork, "checkout", "--quiet", "-b", branch)
    return fork


def _write_config(tmp_path: Path, *, repo_path: Path, db_path: Path) -> Path:
    cfg = tmp_path / "config.ini"
    cfg.write_text(
        f"[lemonade.repo]\npath = {repo_path}\n[lemonade.rebase]\nbranch = lemonade-fork\n",
        encoding="utf-8",
    )
    return cfg


_real_subprocess_run = subprocess.run
_SubprocessResult = subprocess.CompletedProcess[str]


def _passthrough_subprocess(cmd: list[str], *args: Any, **kwargs: Any) -> _SubprocessResult:
    if cmd[:1] == ["cmake"]:
        return _fake_completed(returncode=0)
    if cmd[:1] == ["docker"]:
        if cmd[1] == "build":
            return _fake_completed(returncode=0)
        if cmd[1] == "compose":
            return _fake_completed(returncode=0)
        if cmd[1] == "run":
            return _fake_completed(returncode=0)
        if cmd[1] == "inspect":
            return _fake_completed(returncode=0, stdout="sha256:deadbeefcafe\n")
        if cmd[1] == "tag":
            return _fake_completed(returncode=0)
        if cmd[1] == "images":
            return _fake_completed(returncode=0, stdout="lemonade:prev0000")
        if cmd[1] == "rmi":
            return _fake_completed(returncode=0)
        return _fake_completed(returncode=1, stderr=f"unexpected docker cmd: {cmd}")
    return cast(_SubprocessResult, _real_subprocess_run(cmd, *args, **kwargs))  # noqa: S603 -- test passthrough


# Regex for the operator-facing summary line.
_SUMMARY_RE = re.compile(
    r"^\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2} "
    r"run_id=\d+ outcome=\S+ stage=\S+ upstream=\S+ image=\S+ duration=\S+$"
)


def _first_non_empty_line(stdout: str) -> str:
    for line in stdout.splitlines():
        if line.strip():
            return line
    return ""


# ----------------------------------------------------------------------
# Tests
# ----------------------------------------------------------------------


def test_run_first_line_is_summary_line(tmp_path: Path) -> None:
    """A successful ``run`` starts its stdout with the summary line."""
    bare = _make_bare_upstream(tmp_path)
    _seed_upstream(bare, {"README.md": "hi\n"})
    fork = _make_fork(tmp_path, bare)
    db_path = tmp_path / "state.db"
    cfg = _write_config(tmp_path, repo_path=fork, db_path=db_path)

    runner = CliRunner()
    with patch("subprocess.run", side_effect=_passthrough_subprocess):
        result = runner.invoke(
            main,
            ["--config", str(cfg), "run"],
            env={"LEMONADE_UPDATER_DB": str(db_path)},
        )
    assert result.exit_code == 0, result.output

    first = _first_non_empty_line(result.output)
    assert _SUMMARY_RE.match(first), (
        f"first non-empty line of stdout is not a summary line; got: {first!r}\n"
        f"full output:\n{result.output}"
    )


def test_run_summary_line_mentions_outcome_success_and_run_id(tmp_path: Path) -> None:
    """The summary line for a successful run carries outcome=success + the row id."""
    bare = _make_bare_upstream(tmp_path)
    _seed_upstream(bare, {"README.md": "hi\n"})
    fork = _make_fork(tmp_path, bare)
    db_path = tmp_path / "state.db"
    cfg = _write_config(tmp_path, repo_path=fork, db_path=db_path)

    runner = CliRunner()
    with patch("subprocess.run", side_effect=_passthrough_subprocess):
        result = runner.invoke(
            main,
            ["--config", str(cfg), "run"],
            env={"LEMONADE_UPDATER_DB": str(db_path)},
        )
    assert result.exit_code == 0, result.output

    first = _first_non_empty_line(result.output)
    assert "outcome=success" in first, f"summary line missing outcome=success: {first!r}"
    # Look up the actual id that was assigned.
    with sqlite3.connect(db_path) as conn:
        row_id = conn.execute("SELECT id FROM runs ORDER BY id DESC LIMIT 1").fetchone()[0]
    assert f"run_id={row_id}" in first, f"summary line missing run_id={row_id}: {first!r}"


def test_run_summary_line_appears_before_any_json_event(tmp_path: Path) -> None:
    """The summary line is plain text, NOT a JSON object, and precedes JSON events."""
    bare = _make_bare_upstream(tmp_path)
    _seed_upstream(bare, {"README.md": "hi\n"})
    fork = _make_fork(tmp_path, bare)
    db_path = tmp_path / "state.db"
    cfg = _write_config(tmp_path, repo_path=fork, db_path=db_path)

    runner = CliRunner()
    with patch("subprocess.run", side_effect=_passthrough_subprocess):
        result = runner.invoke(
            main,
            ["--config", str(cfg), "run"],
            env={"LEMONADE_UPDATER_DB": str(db_path)},
        )
    assert result.exit_code == 0, result.output

    lines = [line for line in result.output.splitlines() if line.strip()]
    # The first line is the summary (NOT a JSON object).
    assert not lines[0].startswith("{"), (
        f"first non-empty line is a JSON event: {lines[0]!r}\nfull output:\n{result.output}"
    )
    # The second line (or later) is a JSON event.
    json_lines = [line for line in lines[1:] if line.startswith("{")]
    assert json_lines, f"no JSON events found after the summary line; full output:\n{result.output}"
