"""Tests for lemonade_updater.git_ops.

Slice 004: fetch_upstream helper.
"""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from lemonade_updater import git_ops


def _run_git(cwd: Path, *args: str, check: bool = True) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", *args],
        cwd=cwd,
        capture_output=True,
        text=True,
        check=check,
    )


def _make_fake_upstream(tmp_path: Path) -> Path:
    """Create a tiny fake lemonade repo with one commit on main."""
    upstream = tmp_path / "upstream"
    upstream.mkdir()
    _run_git(upstream, "init", "--quiet", "--initial-branch=main")
    _run_git(upstream, "config", "user.email", "fixture@example.com")
    _run_git(upstream, "config", "user.name", "Fixture")
    (upstream / "README.md").write_text("upstream\n", encoding="utf-8")
    _run_git(upstream, "add", "-A")
    _run_git(upstream, "commit", "--quiet", "-m", "initial")
    return upstream


def _make_fork_pointing_at(tmp_path: Path, upstream: Path) -> Path:
    """Create a fork repo with 'origin' pointing at the fake upstream."""
    fork = tmp_path / "fork"
    fork.mkdir()
    _run_git(fork, "init", "--quiet", "--initial-branch=main")
    _run_git(fork, "config", "user.email", "fixture@example.com")
    _run_git(fork, "config", "user.name", "Fork")
    _run_git(fork, "remote", "add", "origin", str(upstream))
    _run_git(fork, "fetch", "--quiet", "origin", "main")
    _run_git(fork, "reset", "--hard", "--quiet", "origin/main")
    return fork


def test_fetch_upstream_returns_remote_main_sha(tmp_path: Path) -> None:
    """fetch_upstream(path) returns the SHA of origin/main after fetch."""
    upstream = _make_fake_upstream(tmp_path)
    fork = _make_fork_pointing_at(tmp_path, upstream)
    expected_sha = _run_git(upstream, "rev-parse", "main").stdout.strip()

    sha = git_ops.fetch_upstream(fork, remote="origin", branch="main")

    assert sha == expected_sha
    assert len(sha) >= 7  # short or long SHA both acceptable
    # The remote tracking ref was actually updated.
    assert _run_git(fork, "rev-parse", "origin/main").stdout.strip() == expected_sha


def test_fetch_upstream_picks_up_new_upstream_commit(tmp_path: Path) -> None:
    """After a new commit is added to upstream, fetch_upstream returns the new SHA."""
    upstream = _make_fake_upstream(tmp_path)
    fork = _make_fork_pointing_at(tmp_path, upstream)

    first_sha = git_ops.fetch_upstream(fork, remote="origin", branch="main")
    assert first_sha == _run_git(upstream, "rev-parse", "main").stdout.strip()

    # Advance upstream with a new commit.
    (upstream / "README.md").write_text("upstream updated\n", encoding="utf-8")
    _run_git(upstream, "add", "-A")
    _run_git(upstream, "commit", "--quiet", "-m", "upstream change")
    new_sha = _run_git(upstream, "rev-parse", "main").stdout.strip()
    assert new_sha != first_sha

    fetched = git_ops.fetch_upstream(fork, remote="origin", branch="main")
    assert fetched == new_sha


def test_fetch_upstream_raises_git_error_on_bad_remote(tmp_path: Path) -> None:
    """fetch_upstream raises GitError when the remote does not exist."""
    fork = tmp_path / "fork"
    fork.mkdir()
    _run_git(fork, "init", "--quiet", "--initial-branch=main")
    _run_git(fork, "config", "user.email", "fixture@example.com")
    _run_git(fork, "config", "user.name", "Fork")

    from lemonade_updater.errors import GitError

    with pytest.raises(GitError):
        git_ops.fetch_upstream(fork, remote="origin", branch="main")
