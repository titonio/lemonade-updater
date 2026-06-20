"""Tests for :mod:`lemonade_updater.build` (slices 008 + 009).

Slice 008 wired Gate A (``host_build``); slice 009 extends the module
with Gate B (``docker_build`` + ``binary_sanity``).

All docker-touching tests mock ``subprocess.run`` so the suite passes
on hosts without docker. The DOCKER_GATED tests exercise the real CLI
against a fixture Dockerfile.
"""

from __future__ import annotations

import os
import subprocess
from pathlib import Path
from typing import Any

import pytest

from lemonade_updater import build

_SubprocessResult = subprocess.CompletedProcess[str]


def _fake_completed(
    returncode: int = 0, stdout: str = "", stderr: str = ""
) -> subprocess.CompletedProcess[str]:
    """Build a CompletedProcess-like object as subprocess.run would return."""
    return subprocess.CompletedProcess(args=[], returncode=returncode, stdout=stdout, stderr=stderr)


def test_host_build_skips_when_build_dir_missing(tmp_path: Path) -> None:
    """Slice 008 regression: host_build returns success-with-notes when no build/."""
    result = build.host_build(tmp_path)
    assert result.exit_code == 0
    assert result.notes == "build directory not present; skipping"
    assert result.duration_seconds == 0.0
    assert result.last_stderr_lines == []


def test_docker_build_runs_docker_with_git_sha_tag(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """docker_build shells out to `docker build -t lemonade:<git-sha> .` from repo root.

    The git SHA comes from `git rev-parse HEAD`; the build command uses
    the resolved SHA (not the literal "HEAD") so the resulting tag is
    stable across processes.
    """
    fork = tmp_path / "fork"
    fork.mkdir()
    subprocess.run(  # noqa: S603 -- test setup
        ["git", "init", "--quiet", "--initial-branch=main"],
        cwd=fork,
        check=True,
        capture_output=True,
    )
    subprocess.run(  # noqa: S603 -- test setup
        ["git", "config", "user.email", "fixture@example.com"],
        cwd=fork,
        check=True,
        capture_output=True,
    )
    subprocess.run(  # noqa: S603 -- test setup
        ["git", "config", "user.name", "Fixture"],
        cwd=fork,
        check=True,
        capture_output=True,
    )
    (fork / "README.md").write_text("hi\n", encoding="utf-8")
    subprocess.run(  # noqa: S603 -- test setup
        ["git", "add", "-A"],
        cwd=fork,
        check=True,
        capture_output=True,
    )
    subprocess.run(  # noqa: S603 -- test setup
        ["git", "commit", "--quiet", "-m", "initial"],
        cwd=fork,
        check=True,
        capture_output=True,
    )
    expected_sha = subprocess.run(  # noqa: S603 -- test setup
        ["git", "rev-parse", "HEAD"],
        cwd=fork,
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()

    calls: list[list[str]] = []

    def fake_run(
        cmd: list[str],
        *args: Any,
        **kwargs: Any,
    ) -> _SubprocessResult:
        calls.append(cmd)
        # `git rev-parse HEAD` -> return the SHA, else mimic a docker success.
        if cmd[:2] == ["git", "rev-parse"] and cmd[2:] == ["HEAD"]:
            return _fake_completed(returncode=0, stdout=f"{expected_sha}\n")
        return _fake_completed(returncode=0, stdout="#1 building\n", stderr="")

    monkeypatch.setattr(subprocess, "run", fake_run)

    result = build.docker_build(fork)

    assert result.exit_code == 0, f"docker_build failed: {result}"
    # The docker build invocation must use the SHA, not "HEAD".
    assert [
        "docker",
        "build",
        "-t",
        f"lemonade:{expected_sha}",
        ".",
    ] in calls, f"expected docker build cmd missing; calls={calls}"
    # Cwd was passed as a kwarg to subprocess.run; we trust it was the fork root
    # because the orchestrator only ever invokes docker_build with a known repo.


def test_docker_build_returns_failure_on_non_zero_exit(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """docker_build returns a BuildResult with exit_code != 0 on docker failure."""
    fork = tmp_path / "fork"
    fork.mkdir()

    def fake_run(
        cmd: list[str],
        *args: Any,
        **kwargs: Any,
    ) -> _SubprocessResult:
        if cmd[:2] == ["git", "rev-parse"]:
            return _fake_completed(returncode=0, stdout="abc1234\n")
        return _fake_completed(returncode=1, stderr="docker build error\n")

    monkeypatch.setattr(subprocess, "run", fake_run)

    result = build.docker_build(fork)
    assert result.exit_code == 1
    assert any("docker build error" in line for line in result.last_stderr_lines)


def test_binary_sanity_returns_true_on_exit_zero(monkeypatch: pytest.MonkeyPatch) -> None:
    """binary_sanity returns True when `docker run --rm <image> lemond --help` exits 0."""
    calls: list[list[str]] = []

    def fake_run(
        cmd: list[str],
        *args: Any,
        **kwargs: Any,
    ) -> _SubprocessResult:
        calls.append(cmd)
        return _fake_completed(returncode=0, stdout="lemond -- usage\n")

    monkeypatch.setattr(subprocess, "run", fake_run)

    assert build.binary_sanity("lemonade:abc1234") is True
    assert calls == [["docker", "run", "--rm", "lemonade:abc1234", "lemond", "--help"]]


def test_binary_sanity_returns_false_on_nonzero_exit(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """binary_sanity returns False on any non-zero docker exit code."""

    def fake_run(
        cmd: list[str],
        *args: Any,
        **kwargs: Any,
    ) -> _SubprocessResult:
        return _fake_completed(returncode=2, stderr="lemond: command not found\n")

    monkeypatch.setattr(subprocess, "run", fake_run)

    assert build.binary_sanity("lemonade:bad") is False


# -- Docker-gated tests ----------------------------------------------------
#
# These run the real `docker build` + `docker run` against a fixture
# Dockerfile so the agent actually builds and sanity-checks an image.
# Gated behind DOCKER_TESTS=1.

docker_required = pytest.mark.skipif(
    not os.environ.get("DOCKER_TESTS"),
    reason="DOCKER_TESTS env var not set; skipping docker-dependent test",
)


@docker_required
def test_docker_build_runs(tmp_path: Path) -> None:
    """docker_build against a fixture Dockerfile exits 0 and produces a real image.

    Acceptance: the `docker build -t lemonade:<sha> .` invocation
    succeeds against a tiny Dockerfile in tmp_path. We then
    `docker rmi` the image to clean up.
    """
    fork = tmp_path / "fork"
    fork.mkdir()
    # Minimal Dockerfile that exits 0 in <1s.
    (fork / "Dockerfile").write_text('FROM alpine:3.19\nCMD ["echo", "hi"]\n', encoding="utf-8")
    subprocess.run(  # noqa: S603 -- test setup
        ["git", "init", "--quiet", "--initial-branch=main"],
        cwd=fork,
        check=True,
        capture_output=True,
    )
    subprocess.run(  # noqa: S603 -- test setup
        ["git", "config", "user.email", "fixture@example.com"],
        cwd=fork,
        check=True,
        capture_output=True,
    )
    subprocess.run(  # noqa: S603 -- test setup
        ["git", "config", "user.name", "Fixture"],
        cwd=fork,
        check=True,
        capture_output=True,
    )
    subprocess.run(  # noqa: S603 -- test setup
        ["git", "add", "-A"],
        cwd=fork,
        check=True,
        capture_output=True,
    )
    subprocess.run(  # noqa: S603 -- test setup
        ["git", "commit", "--quiet", "-m", "fixture dockerfile"],
        cwd=fork,
        check=True,
        capture_output=True,
    )
    sha = subprocess.run(  # noqa: S603 -- test setup
        ["git", "rev-parse", "HEAD"],
        cwd=fork,
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()

    try:
        result = build.docker_build(fork)
        assert result.exit_code == 0, (
            f"docker_build exit={result.exit_code}: " f"stderr_tail={result.last_stderr_lines}"
        )
        # Confirm the image exists.
        check = subprocess.run(  # noqa: S603 -- test cleanup verify
            ["docker", "images", "-q", f"lemonade:{sha}"],
            capture_output=True,
            text=True,
            check=False,
        )
        assert check.stdout.strip(), f"lemonade:{sha} was not built"
    finally:
        subprocess.run(  # noqa: S603 -- test cleanup
            ["docker", "rmi", "-f", f"lemonade:{sha}"],
            capture_output=True,
            check=False,
        )


@docker_required
def test_binary_sanity(tmp_path: Path) -> None:
    """binary_sanity returns True against a real Dockerfile-based image.

    The fixture image installs bash and exposes a `lemond` shim that
    prints `--help` text on `--help` and exits 0. We build + tag +
    sanity-check, then clean up.
    """
    fork = tmp_path / "fork"
    fork.mkdir()
    (fork / "Dockerfile").write_text(
        "FROM alpine:3.19\n"
        "RUN mkdir -p /usr/local/bin && "
        'printf "#!/bin/sh\\necho lemond --help\\nexit 0\\n" > /usr/local/bin/lemond && '
        "chmod +x /usr/local/bin/lemond\n"
        "ENTRYPOINT []\n",
        encoding="utf-8",
    )
    subprocess.run(  # noqa: S603 -- test setup
        ["git", "init", "--quiet", "--initial-branch=main"],
        cwd=fork,
        check=True,
        capture_output=True,
    )
    subprocess.run(  # noqa: S603 -- test setup
        ["git", "config", "user.email", "fixture@example.com"],
        cwd=fork,
        check=True,
        capture_output=True,
    )
    subprocess.run(  # noqa: S603 -- test setup
        ["git", "config", "user.name", "Fixture"],
        cwd=fork,
        check=True,
        capture_output=True,
    )
    subprocess.run(  # noqa: S603 -- test setup
        ["git", "add", "-A"],
        cwd=fork,
        check=True,
        capture_output=True,
    )
    subprocess.run(  # noqa: S603 -- test setup
        ["git", "commit", "--quiet", "-m", "fixture lemond"],
        cwd=fork,
        check=True,
        capture_output=True,
    )
    sha = subprocess.run(  # noqa: S603 -- test setup
        ["git", "rev-parse", "HEAD"],
        cwd=fork,
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()

    build_result = build.docker_build(fork)
    assert build_result.exit_code == 0, build_result
    try:
        assert build.binary_sanity(f"lemonade:{sha}") is True
    finally:
        subprocess.run(  # noqa: S603 -- test cleanup
            ["docker", "rmi", "-f", f"lemonade:{sha}"],
            capture_output=True,
            check=False,
        )


# Silence unused-import warning for `Any` (kept for future test helpers).
_ = Any
