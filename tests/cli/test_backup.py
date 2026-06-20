"""Tests for lemonade_updater.backup.

Slice 005: backup + rollback primitives.

The non-Docker tests run against a real temp git repo (created via
``git init``) and assert behaviour using the actual git CLI. Docker
tests are gated behind the ``DOCKER_TESTS=1`` env var so the suite
passes on hosts without Docker.

The image-tag primitives (``tag_image``, ``list_retained_images``,
``prune_images``, ``previous_image_sha``) live in
:mod:`lemonade_updater.git_ops` per the slice-005 acceptance
criteria but are re-exported from :mod:`lemonade_updater.backup` for
a single import surface.
"""

from __future__ import annotations

import os
import subprocess
from pathlib import Path
from typing import Any

import pytest

from lemonade_updater import backup, git_ops


def _run_git(cwd: Path, *args: str, check: bool = True) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", *args],
        cwd=cwd,
        capture_output=True,
        text=True,
        check=check,
    )


def _make_fork_with_two_commits(tmp_path: Path) -> Path:
    """Create a fake fork repo with two commits on main and a local user.

    Returns the fork path. The current HEAD has two commits: an
    ``initial`` commit and a ``second`` commit (a README update).
    """
    fork = tmp_path / "fork"
    fork.mkdir()
    _run_git(fork, "init", "--quiet", "--initial-branch=main")
    _run_git(fork, "config", "user.email", "fixture@example.com")
    _run_git(fork, "config", "user.name", "Fixture")

    (fork / "README.md").write_text("initial\n", encoding="utf-8")
    _run_git(fork, "add", "-A")
    _run_git(fork, "commit", "--quiet", "-m", "initial")

    (fork / "README.md").write_text("second\n", encoding="utf-8")
    _run_git(fork, "add", "-A")
    _run_git(fork, "commit", "--quiet", "-m", "second")

    return fork


# -- Non-Docker tests: backup + restore against a real temp git repo -------


def test_capture_and_restore_round_trip(tmp_path: Path) -> None:
    """Capture backup, advance HEAD, restore -> HEAD matches captured ref."""
    fork = _make_fork_with_two_commits(tmp_path)
    captured_head_sha = _run_git(fork, "rev-parse", "HEAD").stdout.strip()

    ref = backup.capture_backup(fork)

    # Advance HEAD with a new commit so we can detect the restore.
    (fork / "README.md").write_text("third\n", encoding="utf-8")
    _run_git(fork, "add", "-A")
    _run_git(fork, "commit", "--quiet", "-m", "third")
    advanced_head_sha = _run_git(fork, "rev-parse", "HEAD").stdout.strip()
    assert advanced_head_sha != captured_head_sha

    backup.restore_backup(fork, ref)

    restored_head_sha = _run_git(fork, "rev-parse", "HEAD").stdout.strip()
    assert restored_head_sha == captured_head_sha


def test_bundle_written(tmp_path: Path) -> None:
    """capture_backup writes the bundle file at the expected path."""
    fork = _make_fork_with_two_commits(tmp_path)

    ref = backup.capture_backup(fork)

    assert ref.bundle_path.exists()
    assert ref.bundle_path.is_file()
    # Bundle path is under .lemonade-updater/backups/<ts>.bundle in the repo.
    assert ref.bundle_path.parent == fork / ".lemonade-updater" / "backups"
    assert ref.bundle_path.name == f"{ref.timestamp}.bundle"


def test_capture_creates_ref_pointing_at_head(tmp_path: Path) -> None:
    """The backup ref points at the fork's current HEAD at capture time."""
    fork = _make_fork_with_two_commits(tmp_path)
    head_sha = _run_git(fork, "rev-parse", "HEAD").stdout.strip()

    ref = backup.capture_backup(fork)

    assert ref.ref_name.startswith("refs/lemonade-updater/backup-")
    # The ref actually resolves to HEAD at capture time.
    ref_sha = _run_git(fork, "rev-parse", ref.ref_name).stdout.strip()
    assert ref_sha == head_sha


def test_restore_noop_when_already_at_backup(tmp_path: Path) -> None:
    """restore_backup is a no-op when the working tree is already at the backup ref."""
    fork = _make_fork_with_two_commits(tmp_path)
    ref = backup.capture_backup(fork)

    # HEAD is already at the backup ref. Restore should not raise.
    backup.restore_backup(fork, ref)

    head_sha = _run_git(fork, "rev-parse", "HEAD").stdout.strip()
    ref_sha = _run_git(fork, "rev-parse", ref.ref_name).stdout.strip()
    assert head_sha == ref_sha


def test_restore_succeeds_when_bundle_missing(tmp_path: Path) -> None:
    """If the bundle file is gone (already pruned), restore still works from the ref alone."""
    fork = _make_fork_with_two_commits(tmp_path)
    head_sha_before = _run_git(fork, "rev-parse", "HEAD").stdout.strip()

    ref = backup.capture_backup(fork)
    # Simulate the bundle having been cleaned up.
    ref.bundle_path.unlink()

    # Advance HEAD.
    (fork / "README.md").write_text("third\n", encoding="utf-8")
    _run_git(fork, "add", "-A")
    _run_git(fork, "commit", "--quiet", "-m", "third")

    backup.restore_backup(fork, ref)

    restored_head_sha = _run_git(fork, "rev-parse", "HEAD").stdout.strip()
    assert restored_head_sha == head_sha_before


# -- Docker-gated tests ----------------------------------------------------
#
# These mock subprocess.run (not subprocess.Popen) because the
# implementation uses subprocess.run with capture_output=True. The
# mocks drive the docker CLI exactly as the code calls it.


docker_required = pytest.mark.skipif(
    not os.environ.get("DOCKER_TESTS"),
    reason="DOCKER_TESTS env var not set; skipping docker-dependent test",
)


def _fake_completed(
    returncode: int = 0, stdout: str = "", stderr: str = ""
) -> subprocess.CompletedProcess[str]:
    """Build a CompletedProcess-like object as subprocess.run would return."""
    return subprocess.CompletedProcess(args=[], returncode=returncode, stdout=stdout, stderr=stderr)


@docker_required
def test_tag_image_runs_docker_tag(monkeypatch: pytest.MonkeyPatch) -> None:
    """tag_image shells out to `docker tag lemonade:<sha> lemonade:current`."""
    calls: list[list[str]] = []

    def fake_run(
        cmd: list[str],
        *args: Any,
        **kwargs: Any,
    ) -> subprocess.CompletedProcess[str]:
        calls.append(cmd)
        return _fake_completed(returncode=0)

    monkeypatch.setattr(subprocess, "run", fake_run)

    git_ops.tag_image("abc1234")

    assert calls == [["docker", "tag", "lemonade:abc1234", "lemonade:current"]]


@docker_required
def test_list_retained_images_parses_docker_output(monkeypatch: pytest.MonkeyPatch) -> None:
    """list_retained_images parses `docker images` lemonade:* output into a list."""

    def fake_run(
        cmd: list[str],
        *args: Any,
        **kwargs: Any,
    ) -> subprocess.CompletedProcess[str]:
        assert cmd[:3] == ["docker", "images", "--format"]
        return _fake_completed(
            returncode=0,
            stdout="lemonade:abc1234\nlemonade:def5678\n",
        )

    monkeypatch.setattr(subprocess, "run", fake_run)

    tags = git_ops.list_retained_images()

    assert tags == ["lemonade:abc1234", "lemonade:def5678"]


@docker_required
def test_prune_images_keeps_last_n(monkeypatch: pytest.MonkeyPatch) -> None:
    """prune_images(keep_last_n=5) calls docker rmi for all but the 5 most recent images.

    "Most recent" is determined by image creation time via `docker inspect`,
    not by tag lex order.
    """
    rm_calls: list[list[str]] = []

    # Eight images in the order docker would return them from `docker images`.
    tags = [f"lemonade:img{i}" for i in range(8)]
    images_stdout = "\n".join(tags) + "\n"

    def fake_run(
        cmd: list[str],
        *args: Any,
        **kwargs: Any,
    ) -> subprocess.CompletedProcess[str]:
        if cmd[:1] != ["docker"]:
            return _fake_completed(returncode=1, stderr="unexpected")

        if cmd[1] == "images":
            return _fake_completed(returncode=0, stdout=images_stdout)

        if cmd[1] == "inspect":
            # cmd is ["docker", "inspect", "--format", "{{.Created}}", tag]
            tag = cmd[-1]
            # tag like "lemonade:img3" -> Created timestamp
            n = int(tag.split("img")[1])
            return _fake_completed(
                returncode=0,
                stdout=f"2026-06-20T00:0{n}:00Z",
            )

        if cmd[1] == "rmi":
            rm_calls.append(cmd)
            return _fake_completed(returncode=0)

        return _fake_completed(returncode=1, stderr=f"unexpected cmd: {cmd}")

    monkeypatch.setattr(subprocess, "run", fake_run)

    git_ops.prune_images(keep_last_n=5)

    # The 3 oldest (img0, img1, img2) should be removed.
    removed = {tuple(c[2:]) for c in rm_calls if c[1] == "rmi"}
    assert ("lemonade:img0",) in removed
    assert ("lemonade:img1",) in removed
    assert ("lemonade:img2",) in removed
    # The 5 most recent must not be in the rmi call.
    assert ("lemonade:img3",) not in removed
    assert ("lemonade:img7",) not in removed


@docker_required
def test_previous_image_sha_returns_most_recent(monkeypatch: pytest.MonkeyPatch) -> None:
    """previous_image_sha inspects image creation time and returns the newest SHA."""
    tags = [f"lemonade:img{i}" for i in range(3)]
    images_stdout = "\n".join(tags) + "\n"
    created_for = {
        "lemonade:img0": "2026-06-19T00:00:00Z",
        "lemonade:img1": "2026-06-20T00:00:00Z",
        "lemonade:img2": "2026-06-21T00:00:00Z",
    }

    def fake_run(
        cmd: list[str],
        *args: Any,
        **kwargs: Any,
    ) -> subprocess.CompletedProcess[str]:
        if cmd[:1] != ["docker"]:
            return _fake_completed(returncode=1, stderr="unexpected")
        if cmd[1] == "images":
            return _fake_completed(returncode=0, stdout=images_stdout)
        if cmd[1] == "inspect":
            tag = cmd[-1]
            return _fake_completed(returncode=0, stdout=created_for[tag])
        return _fake_completed(returncode=1, stderr=f"unexpected cmd: {cmd}")

    monkeypatch.setattr(subprocess, "run", fake_run)

    assert git_ops.previous_image_sha() == "img2"


@docker_required
def test_previous_image_sha_returns_none_when_no_images(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """previous_image_sha returns None when there are no retained images."""

    def fake_run(
        cmd: list[str],
        *args: Any,
        **kwargs: Any,
    ) -> subprocess.CompletedProcess[str]:
        return _fake_completed(returncode=0, stdout="")

    monkeypatch.setattr(subprocess, "run", fake_run)

    assert git_ops.previous_image_sha() is None
