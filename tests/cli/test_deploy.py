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
    """``compose_up`` runs ``docker compose -p <project> -f <file> up -d``."""
    _reset_calls()
    compose_file = tmp_path / "compose.yaml"
    compose_file.write_text("services: {}\n", encoding="utf-8")
    with patch("subprocess.run", side_effect=_record_subprocess):
        deploy.compose_up(compose_file, "lemonade-updater")
    assert _calls == [
        ["docker", "compose", "-p", "lemonade-updater", "-f", str(compose_file), "up", "-d"]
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

    def _failing(cmd: list[str], *args: Any, **kwargs: Any) -> subprocess.CompletedProcess[str]:
        return _fake_completed(returncode=1, stderr="compose failed: no such image")

    with patch("subprocess.run", side_effect=_failing):
        with pytest.raises(LemonadeError):
            deploy.compose_up(compose_file, "lemonade-updater")


def test_deploy_error_inherits_from_lemonade_error(tmp_path: Path) -> None:
    """DeployError must be catchable as a LemonadeError."""
    assert issubclass(deploy.DeployError, LemonadeError)
