"""Slice 012: the orchestrator writes a per-run log file when given a path.

The CLI ``run`` subcommand passes ``logs/run-<timestamp>.log`` to
``run_workflow``. The orchestrator writes a copy of the run log
(summary line first, then JSON events) to that file so the
``log`` subcommand can grep it later.
"""

from __future__ import annotations

import re
import subprocess
from pathlib import Path
from typing import Any, cast
from unittest.mock import patch

from click.testing import CliRunner

from lemonade_updater.cli import main

# ----------------------------------------------------------------------
# Helpers (subset of the run summary test)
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


def _passthrough_subprocess(cmd: list[str], *args: Any, **kwargs: Any) -> Any:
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
    return cast(Any, _real_subprocess_run(cmd, *args, **kwargs))


_SUMMARY_RE = re.compile(
    r"^\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2} "
    r"run_id=\d+ outcome=\S+ stage=\S+ upstream=\S+ image=\S+ duration=\S+$"
)


def test_run_writes_per_run_log_file_to_log_dir(tmp_path: Path) -> None:
    """``lemonade-updater run`` writes a ``run-*.log`` file under logs/."""
    bare = _make_bare_upstream(tmp_path)
    _seed_upstream(bare, {"README.md": "hi\n"})
    fork = _make_fork(tmp_path, bare)
    db_path = tmp_path / "state.db"
    cfg = _write_config(tmp_path, repo_path=fork, db_path=db_path)
    log_dir = tmp_path / "logs"

    runner = CliRunner()
    with patch("subprocess.run", side_effect=_passthrough_subprocess):
        result = runner.invoke(
            main,
            [
                "--config",
                str(cfg),
                "--db-path",
                str(db_path),
                "--log-dir",
                str(log_dir),
                "run",
            ],
        )
    assert result.exit_code == 0, result.output

    # The log file was written.
    log_files = sorted(log_dir.glob("run-*.log"))
    assert log_files, f"no run-*.log file under {log_dir}; output:\n{result.output}"
    # First non-empty line is the summary line.
    first = log_files[0].read_text(encoding="utf-8").splitlines()[0]
    assert _SUMMARY_RE.match(first), (
        f"first non-empty line of the run log is not a summary line; got: {first!r}"
    )
