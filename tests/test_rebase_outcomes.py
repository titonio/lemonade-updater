"""Tests for git_ops rebase orchestration primitives (slice 006).

These tests cover:
- RebaseOutcome enum (FAST_FORWARD | CLEAN | CONFLICT | UP_TO_DATE)
- current_head: returns the HEAD SHA of a working repo.
- start_rebase: detects each of the four outcomes.
- abort_rebase: idempotent (safe to call when no rebase is in progress).
- conflicted_files: lists unmerged paths when a rebase is paused.

Network-free: each test builds a tiny bare upstream + a fork clone in
``tmp_path``.
"""

from __future__ import annotations

import enum
import subprocess
from pathlib import Path

from lemonade_updater import git_ops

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


def _make_bare_upstream(tmp_path: Path) -> Path:
    """Create an empty bare git repo at tmp_path/upstream.git."""
    bare = tmp_path / "upstream.git"
    bare.mkdir()
    _run_git(bare, "init", "--quiet", "--bare", "--initial-branch=main")
    return bare


def _seed_upstream_with_files(bare: Path, files: dict[str, str]) -> str:
    """Create a working tree, commit ``files``, push to ``bare``, return SHA."""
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


def _make_fork(tmp_path: Path, bare: Path, *, branch: str = "lemonade-fork") -> Path:
    """Clone ``bare`` into tmp_path/fork, create ``branch`` at origin/main."""
    fork = tmp_path / "fork"
    _run_git(tmp_path, "clone", "--quiet", str(bare), str(fork))
    _run_git(fork, "config", "user.email", "fixture@example.com")
    _run_git(fork, "config", "user.name", "Fork")
    _run_git(fork, "checkout", "--quiet", "-b", branch)
    return fork


# ----------------------------------------------------------------------
# RebaseOutcome enum
# ----------------------------------------------------------------------


def test_rebase_outcome_has_four_values() -> None:
    """RebaseOutcome exposes FAST_FORWARD, CLEAN, CONFLICT, UP_TO_DATE."""
    assert hasattr(git_ops, "RebaseOutcome")
    cls = git_ops.RebaseOutcome
    assert isinstance(cls, type) and issubclass(cls, enum.Enum)
    values = {m.name for m in cls}
    assert values == {"FAST_FORWARD", "CLEAN", "CONFLICT", "UP_TO_DATE"}


# ----------------------------------------------------------------------
# current_head
# ----------------------------------------------------------------------


def test_current_head_returns_head_sha(tmp_path: Path) -> None:
    """current_head returns the SHA at HEAD of the fork."""
    bare = _make_bare_upstream(tmp_path)
    _seed_upstream_with_files(bare, {"README.md": "hi\n"})
    fork = _make_fork(tmp_path, bare)
    expected = _run_git(fork, "rev-parse", "HEAD").stdout.strip()

    assert git_ops.current_head(fork) == expected


# ----------------------------------------------------------------------
# start_rebase -- the four outcomes
# ----------------------------------------------------------------------


def test_start_rebase_up_to_date(tmp_path: Path) -> None:
    """When fork HEAD == upstream, start_rebase returns UP_TO_DATE."""
    bare = _make_bare_upstream(tmp_path)
    _seed_upstream_with_files(bare, {"README.md": "hi\n"})
    fork = _make_fork(tmp_path, bare)

    upstream_sha = _run_git(fork, "rev-parse", "origin/main").stdout.strip()
    outcome = git_ops.start_rebase(fork, upstream_sha)

    assert outcome == git_ops.RebaseOutcome.UP_TO_DATE


def test_start_rebase_fast_forward(tmp_path: Path) -> None:
    """When fork has no local commits but upstream moved, returns FAST_FORWARD.

    Detection: HEAD advances AND zero local commits were applied.
    """
    bare = _make_bare_upstream(tmp_path)
    _seed_upstream_with_files(bare, {"README.md": "hi\n"})
    fork = _make_fork(tmp_path, bare)

    # Now advance upstream with a fresh commit on a file the fork does not touch.
    work = bare.parent / "_upstream_work"
    (work / "CHANGELOG.md").write_text("changelog\n", encoding="utf-8")
    _run_git(work, "add", "-A")
    _run_git(work, "commit", "--quiet", "-m", "upstream change")
    _run_git(work, "push", "--quiet", "origin", "main")
    upstream_sha = _run_git(work, "rev-parse", "HEAD").stdout.strip()
    # Fork must fetch before it knows the upstream SHA.
    _run_git(fork, "fetch", "--quiet", "origin", "main")

    # Fork HEAD is still at the OLD upstream; no fork commits yet.
    # After rebase, fork HEAD should equal upstream_sha with no rebase work applied.
    fork_head_before = _run_git(fork, "rev-parse", "HEAD").stdout.strip()
    assert fork_head_before != upstream_sha

    outcome = git_ops.start_rebase(fork, upstream_sha)

    assert outcome == git_ops.RebaseOutcome.FAST_FORWARD
    assert _run_git(fork, "rev-parse", "HEAD").stdout.strip() == upstream_sha


def test_start_rebase_clean(tmp_path: Path) -> None:
    """When fork has its own commits AND upstream has compatible new commits,
    start_rebase reapplies the local commits cleanly -> CLEAN.
    """
    bare = _make_bare_upstream(tmp_path)
    _seed_upstream_with_files(bare, {"README.md": "hi\n", "a.txt": "upstream a\n"})
    fork = _make_fork(tmp_path, bare)

    # Fork-side change: touches b.txt (not touched by upstream).
    (fork / "b.txt").write_text("fork b\n", encoding="utf-8")
    _run_git(fork, "add", "-A")
    _run_git(fork, "commit", "--quiet", "-m", "fork: add b.txt")

    # Upstream-side change: touches c.txt (not touched by fork).
    work = bare.parent / "_upstream_work"
    (work / "c.txt").write_text("upstream c\n", encoding="utf-8")
    _run_git(work, "add", "-A")
    _run_git(work, "commit", "--quiet", "-m", "upstream: add c.txt")
    _run_git(work, "push", "--quiet", "origin", "main")
    upstream_sha = _run_git(work, "rev-parse", "HEAD").stdout.strip()
    _run_git(fork, "fetch", "--quiet", "origin", "main")

    outcome = git_ops.start_rebase(fork, upstream_sha)

    assert outcome == git_ops.RebaseOutcome.CLEAN


def test_start_rebase_conflict(tmp_path: Path) -> None:
    """When both sides edit the same file, start_rebase returns CONFLICT."""
    bare = _make_bare_upstream(tmp_path)
    _seed_upstream_with_files(bare, {"conflict.txt": "shared line\n"})
    fork = _make_fork(tmp_path, bare)

    # Fork-side change: edits conflict.txt
    (fork / "conflict.txt").write_text("fork change\n", encoding="utf-8")
    _run_git(fork, "add", "-A")
    _run_git(fork, "commit", "--quiet", "-m", "fork: edit conflict.txt")

    # Upstream-side change: edits the same line.
    work = bare.parent / "_upstream_work"
    (work / "conflict.txt").write_text("upstream change\n", encoding="utf-8")
    _run_git(work, "add", "-A")
    _run_git(work, "commit", "--quiet", "-m", "upstream: edit conflict.txt")
    _run_git(work, "push", "--quiet", "origin", "main")
    upstream_sha = _run_git(work, "rev-parse", "HEAD").stdout.strip()
    _run_git(fork, "fetch", "--quiet", "origin", "main")

    outcome = git_ops.start_rebase(fork, upstream_sha)

    assert outcome == git_ops.RebaseOutcome.CONFLICT


# ----------------------------------------------------------------------
# abort_rebase -- idempotency
# ----------------------------------------------------------------------


def test_abort_rebase_is_idempotent_when_no_rebase_in_progress(tmp_path: Path) -> None:
    """abort_rebase does not raise when no rebase is in progress."""
    bare = _make_bare_upstream(tmp_path)
    _seed_upstream_with_files(bare, {"README.md": "hi\n"})
    fork = _make_fork(tmp_path, bare)

    # Must not raise.
    git_ops.abort_rebase(fork)

    # And again, twice in a row -- still no-op.
    git_ops.abort_rebase(fork)


def test_abort_rebase_drops_in_progress_rebase(tmp_path: Path) -> None:
    """After a CONFLICT rebase, abort_rebase returns the tree to its prior HEAD."""
    bare = _make_bare_upstream(tmp_path)
    _seed_upstream_with_files(bare, {"conflict.txt": "shared\n"})
    fork = _make_fork(tmp_path, bare)

    (fork / "conflict.txt").write_text("fork change\n", encoding="utf-8")
    _run_git(fork, "add", "-A")
    _run_git(fork, "commit", "--quiet", "-m", "fork: edit")

    work = bare.parent / "_upstream_work"
    (work / "conflict.txt").write_text("upstream change\n", encoding="utf-8")
    _run_git(work, "add", "-A")
    _run_git(work, "commit", "--quiet", "-m", "upstream: edit")
    _run_git(work, "push", "--quiet", "origin", "main")
    upstream_sha = _run_git(work, "rev-parse", "HEAD").stdout.strip()
    _run_git(fork, "fetch", "--quiet", "origin", "main")

    head_before = _run_git(fork, "rev-parse", "HEAD").stdout.strip()
    outcome = git_ops.start_rebase(fork, upstream_sha)
    assert outcome == git_ops.RebaseOutcome.CONFLICT

    git_ops.abort_rebase(fork)

    head_after = _run_git(fork, "rev-parse", "HEAD").stdout.strip()
    assert head_after == head_before


# ----------------------------------------------------------------------
# conflicted_files
# ----------------------------------------------------------------------


def test_conflicted_files_lists_unmerged_paths(tmp_path: Path) -> None:
    """After a CONFLICT rebase, conflicted_files returns the conflicting paths."""
    bare = _make_bare_upstream(tmp_path)
    _seed_upstream_with_files(bare, {"conflict.txt": "shared\n"})
    fork = _make_fork(tmp_path, bare)

    (fork / "conflict.txt").write_text("fork change\n", encoding="utf-8")
    _run_git(fork, "add", "-A")
    _run_git(fork, "commit", "--quiet", "-m", "fork: edit")

    work = bare.parent / "_upstream_work"
    (work / "conflict.txt").write_text("upstream change\n", encoding="utf-8")
    _run_git(work, "add", "-A")
    _run_git(work, "commit", "--quiet", "-m", "upstream: edit")
    _run_git(work, "push", "--quiet", "origin", "main")
    upstream_sha = _run_git(work, "rev-parse", "HEAD").stdout.strip()
    _run_git(fork, "fetch", "--quiet", "origin", "main")

    git_ops.start_rebase(fork, upstream_sha)

    files = git_ops.conflicted_files(fork)
    assert [p.name for p in files] == ["conflict.txt"]
    assert all(isinstance(p, Path) for p in files)


def test_conflicted_files_empty_when_no_rebase_in_progress(tmp_path: Path) -> None:
    """conflicted_files returns an empty list when there is no rebase conflict."""
    bare = _make_bare_upstream(tmp_path)
    _seed_upstream_with_files(bare, {"README.md": "hi\n"})
    fork = _make_fork(tmp_path, bare)

    assert git_ops.conflicted_files(fork) == []


# ----------------------------------------------------------------------
# RebaseConflict exception (slice 006 spec: GitError + RebaseConflict
# are mapped to typed exceptions).
# ----------------------------------------------------------------------


def test_rebase_conflict_exception_carries_file_list() -> None:
    """RebaseConflict stores the conflicted file list passed to its ctor."""
    from lemonade_updater.errors import RebaseConflict

    files = [Path("/a/x"), Path("/a/y")]
    exc = RebaseConflict("test", conflicted_files=files)
    assert exc.conflicted_files == files
    assert str(exc) == "test"


def test_rebase_conflict_default_file_list_is_empty() -> None:
    """RebaseConflict with no files defaults to an empty list."""
    from lemonade_updater.errors import RebaseConflict

    exc = RebaseConflict("test")
    assert exc.conflicted_files == []
