"""Deploy primitives tests (slice 010).

These tests mock ``subprocess.run`` and assert that ``compose_up`` /
``compose_down`` invoke ``docker compose`` with the right arguments,
and that failures raise :class:`DeployError`.
"""

from __future__ import annotations

import subprocess
from pathlib import Path
from typing import Any, cast
from unittest.mock import patch

import pytest

from lemonade_updater import deploy
from lemonade_updater.errors import LemonadeError

# Snapshot the real subprocess.run so the patch helper can call through.
_real_subprocess_run = subprocess.run


def _fake_completed(
    returncode: int = 0, stdout: str = "", stderr: str = ""
) -> subprocess.CompletedProcess[str]:
    return subprocess.CompletedProcess(args=[], returncode=returncode, stdout=stdout, stderr=stderr)


def _record_subprocess(
    cmd: list[str], *args: Any, **kwargs: Any
) -> subprocess.CompletedProcess[str]:
    """Append ``cmd`` to ``_calls`` and return a fake CompletedProcess."""
    _calls.append(list(cmd))  # type: ignore[name-defined]
    if cmd[:2] == ["docker", "compose"]:
        return _fake_completed(returncode=0)
    return cast(subprocess.CompletedProcess[str], _real_subprocess_run(cmd, *args, **kwargs))


_calls: list[list[str]] = []


def _reset_calls() -> None:
    _calls.clear()


def test_compose_up_invokes_docker_compose_up(tmp_path: Path) -> None:
    """``compose_up`` runs ``docker compose down`` then ``up -d``."""
    _reset_calls()
    compose_file = tmp_path / "compose.yaml"
    compose_file.write_text("services: {}\n", encoding="utf-8")
    with patch("subprocess.run", side_effect=_record_subprocess):
        deploy.compose_up(compose_file, "lemonade-updater")
    assert _calls == [
        ["docker", "compose", "-p", "lemonade-updater", "-f", str(compose_file), "down"],
        ["docker", "compose", "-p", "lemonade-updater", "-f", str(compose_file), "up", "-d"],
    ]


def test_compose_down_invokes_docker_compose_down(tmp_path: Path) -> None:
    """``compose_down`` runs ``docker compose -p <project> -f <file> down``."""
    _reset_calls()
    compose_file = tmp_path / "compose.yaml"
    compose_file.write_text("services: {}\n", encoding="utf-8")
    with patch("subprocess.run", side_effect=_record_subprocess):
        deploy.compose_down(compose_file, "lemonade-updater")
    assert _calls == [
        ["docker", "compose", "-p", "lemonade-updater", "-f", str(compose_file), "down"]
    ]


def test_compose_up_raises_deploy_error_on_failure(tmp_path: Path) -> None:
    """A non-zero exit from ``docker compose up`` raises :class:`DeployError`."""
    compose_file = tmp_path / "compose.yaml"
    compose_file.write_text("services: {}\n", encoding="utf-8")

    _call_count = [0]

    def _failing(cmd: list[str], *args: Any, **kwargs: Any) -> subprocess.CompletedProcess[str]:
        # First call (compose down) succeeds; second (compose up) fails.
        _call_count[0] += 1
        if _call_count[0] == 1:
            return _fake_completed(returncode=0)
        return _fake_completed(returncode=1, stderr="compose failed: no such image")

    with patch("subprocess.run", side_effect=_failing):
        with pytest.raises(LemonadeError):
            deploy.compose_up(compose_file, "lemonade-updater")


def test_compose_up_retries_after_container_name_conflict(tmp_path: Path) -> None:
    """``compose_up`` force-removes the conflicting container and retries once."""
    _reset_calls()
    compose_file = tmp_path / "compose.yaml"
    compose_file.write_text("services: {}\n", encoding="utf-8")

    _call_idx = [0]

    def _conflict_then_ok(
        cmd: list[str], *args: Any, **kwargs: Any
    ) -> subprocess.CompletedProcess[str]:
        idx = _call_idx[0]
        _call_idx[0] += 1
        _calls.append(list(cmd))
        if idx == 1:
            # First compose-up attempt: container name conflict.
            return _fake_completed(
                returncode=1,
                stderr=(
                    'Error response from daemon: Conflict. The container name'
                    ' "/lemonade-server" is already in use by container'
                    ' "9699847a65b5...".'
                ),
            )
        return _fake_completed(returncode=0)

    with patch("subprocess.run", side_effect=_conflict_then_ok):
        deploy.compose_up(compose_file, "lemonade-updater")

    assert _calls == [
        ["docker", "compose", "-p", "lemonade-updater", "-f", str(compose_file), "down"],
        ["docker", "compose", "-p", "lemonade-updater", "-f", str(compose_file), "up", "-d"],
        ["docker", "rm", "-f", "lemonade-server"],
        ["docker", "compose", "-p", "lemonade-updater", "-f", str(compose_file), "up", "-d"],
    ]


def test_compose_up_raises_if_retry_also_fails(tmp_path: Path) -> None:
    """If the retry after container-name conflict also fails, raise DeployError."""
    compose_file = tmp_path / "compose.yaml"
    compose_file.write_text("services: {}\n", encoding="utf-8")

    _call_idx = [0]

    def _fail_twice(
        cmd: list[str], *args: Any, **kwargs: Any
    ) -> subprocess.CompletedProcess[str]:
        idx = _call_idx[0]
        _call_idx[0] += 1
        if idx == 0:
            return _fake_completed(returncode=0)  # compose down ok
        if idx == 1:
            return _fake_completed(  # first up: conflict
                returncode=1,
                stderr='The container name "/lemonade-server" is already in use',
            )
        return _fake_completed(returncode=1, stderr="still failing")  # retry also fails

    with patch("subprocess.run", side_effect=_fail_twice):
        with pytest.raises(LemonadeError, match="still failing"):
            deploy.compose_up(compose_file, "lemonade-updater")


def test_deploy_error_inherits_from_lemonade_error(tmp_path: Path) -> None:
    """DeployError must be catchable as a LemonadeError."""
    assert issubclass(deploy.DeployError, LemonadeError)
