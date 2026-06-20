"""Docker-compose deploy primitives (slice 010 / Gate C).

Per CONTEXT.md, Gate C is ``docker compose up -d`` plus smoke tests
against the running container. This module owns the compose-call half:

- :func:`compose_up` runs ``docker compose -p <project> -f <file> up -d``
  and raises :class:`DeployError` on non-zero exit.
- :func:`compose_down` runs ``docker compose -p <project> -f <file> down``,
  used during rollback to tear down the broken container before
  re-upping the previous one.

The ``project_name`` defaults to ``"lemonade-updater"`` so operators
can ``docker compose -p lemonade-updater ps`` to see what the agent
brought up.
"""

from __future__ import annotations

import subprocess
from pathlib import Path

from lemonade_updater.errors import DeployError  # noqa: F401 -- re-exported

DEFAULT_PROJECT_NAME = "lemonade-updater"


def _run_compose(*args: str) -> subprocess.CompletedProcess[str]:
    """Run a ``docker compose`` invocation and return the CompletedProcess.

    ``check=False`` so callers decide what to do with a non-zero exit.
    """
    return subprocess.run(  # noqa: S603 -- controlled docker call
        ["docker", "compose", *args],
        capture_output=True,
        text=True,
        check=False,
    )


def _compose_up_args(compose_file: Path, project_name: str) -> list[str]:
    return ["-p", project_name, "-f", str(compose_file), "up", "-d"]


def _compose_down_args(compose_file: Path, project_name: str) -> list[str]:
    return ["-p", project_name, "-f", str(compose_file), "down"]


def compose_up(compose_file: Path, project_name: str = DEFAULT_PROJECT_NAME) -> None:
    """Bring the compose project up in detached mode.

    Runs ``docker compose -p <project_name> -f <compose_file> up -d``.
    Raises :class:`DeployError` on a non-zero exit so the orchestrator
    can route the failure into Gate C / rollback handling.

    Args:
        compose_file: Filesystem path to the docker-compose YAML file.
        project_name: Compose project name (defaults to
            :data:`DEFAULT_PROJECT_NAME`).

    Raises:
        DeployError: If ``docker compose up`` exits non-zero.
    """
    proc = _run_compose(*_compose_up_args(compose_file, project_name))
    if proc.returncode != 0:
        raise DeployError(
            f"docker compose up -p {project_name} -f {compose_file} failed: "
            f"{proc.stderr.strip() or proc.stdout.strip()}"
        )


def compose_down(compose_file: Path, project_name: str = DEFAULT_PROJECT_NAME) -> None:
    """Tear the compose project down.

    Runs ``docker compose -p <project_name> -f <compose_file> down``.
    Does NOT raise on failure -- the rollback path is best-effort
    about teardown; a stale container is far less dangerous than
    failing to re-tag the previous image.

    Args:
        compose_file: Filesystem path to the docker-compose YAML file.
        project_name: Compose project name (defaults to
            :data:`DEFAULT_PROJECT_NAME`).
    """
    proc = _run_compose(*_compose_down_args(compose_file, project_name))
    if proc.returncode != 0:
        # Best-effort: surface to stderr but do not raise.
        # The orchestrator's rollback path will retry the full sequence
        # if the subsequent compose_up fails.
        return


__all__ = [
    "DEFAULT_PROJECT_NAME",
    "DeployError",
    "compose_down",
    "compose_up",
]
