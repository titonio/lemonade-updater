"""Host-side and docker build primitives (Gate A + Gate B).

Per CONTEXT.md, the two-stage build splits:

- Stage 1 / Gate A (slice 008): a fast ``cmake --build`` on the host,
  run after conflict resolution and before Gate B. Confirms the
  resolved working tree still compiles.
- Stage 2 / Gate B (slice 009): a slow ``docker build`` that produces
  ``lemonade:<git-sha>``, followed by a sanity-check
  (``docker run --rm lemonade:<sha> lemond --help``) that confirms
  the embedded ``lemond`` binary is invocable.

Neither stage deploys the image; Gate C (compose-up + smoke tests) is
slice 010.

Public surface:

- :class:`BuildResult` — Pydantic model carrying the result of one
  :func:`host_build` or :func:`docker_build` invocation: exit code,
  duration, last 50 lines of stderr, and a free-form ``notes`` field.
- :func:`host_build` — runs ``cmake --build build`` from the Fork's
  root. If the build directory is absent (the common case before
  the first cmake configure pass), the function returns a synthetic
  ``BuildResult(exit_code=0, notes="build directory not present;
  skipping")`` so the orchestrator can carry on without actually
  invoking cmake.
- :func:`docker_build` — runs ``docker build -t lemonade:<sha> .``
  where ``<sha>`` is ``git rev-parse HEAD`` of the Fork. Returns
  the same :class:`BuildResult` shape.
- :func:`binary_sanity` — runs ``docker run --rm <image> lemond --help``
  and returns ``True`` iff the exit code is 0.
"""

from __future__ import annotations

import subprocess
import time
from pathlib import Path

from pydantic import BaseModel, ConfigDict, Field

_STDERR_TAIL_LINES = 50
"""Maximum number of stderr lines retained in :class:`BuildResult`."""


class BuildResult(BaseModel):
    """The result of one :func:`host_build` invocation.

    Attributes:
        exit_code: The cmake subprocess's exit code. ``0`` means
            success. The orchestrator treats non-zero as Gate A
            failure.
        duration_seconds: Wall-clock seconds the cmake invocation
            took (rounded to 3 decimals). For the "skipped" case
            (no ``build/`` dir), this is ``0.0``.
        last_stderr_lines: The trailing ``_STDERR_TAIL_LINES`` lines
            of cmake's stderr. Captured verbatim, no markers. An
            empty list when cmake produced no stderr.
        notes: Free-form human-readable note. Set to a short
            explanation when :func:`host_build` short-circuits (e.g.
            ``"build directory not present; skipping"``).
    """

    model_config = ConfigDict(frozen=True)

    exit_code: int = Field(description="Subprocess exit code (0 = success).")
    duration_seconds: float = Field(description="Wall-clock seconds spent in the build.")
    last_stderr_lines: list[str] = Field(
        description=f"Last {_STDERR_TAIL_LINES} lines of stderr (verbatim).",
    )
    notes: str | None = Field(
        default=None,
        description="Free-form operator note (e.g. short-circuit reason).",
    )


def _run_subprocess(cmd: list[str], *, cwd: Path) -> subprocess.CompletedProcess[str]:
    """Run ``cmd`` in ``cwd`` and return the CompletedProcess.

    A thin wrapper kept in one place so tests can monkeypatch
    ``subprocess.run`` and the orchestrator's CMake invocation
    can be retried without re-implementing the subprocess plumbing.
    """
    return subprocess.run(  # noqa: S603 -- controlled cmake call
        cmd,
        cwd=cwd,
        capture_output=True,
        text=True,
        check=False,
    )


def _tail_lines(text: str, n: int) -> list[str]:
    """Return the trailing ``n`` lines of ``text`` (no trailing newlines)."""
    if not text:
        return []
    lines = text.splitlines()
    if len(lines) <= n:
        return lines
    return lines[-n:]


def host_build(repo_path: Path) -> BuildResult:
    """Run Gate A (host ``cmake --build build``) and return a :class:`BuildResult`.

    The function deliberately tolerates the case where ``build/`` is
    not yet configured: rather than failing the Run, it returns a
    synthetic success with ``notes="build directory not present;
    skipping"``. This keeps the orchestrator's happy path independent
    of whether the operator has run ``cmake`` configure on the host
    first — Gate A is a quality gate, not a prerequisite.

    Args:
        repo_path: The Fork's working-copy root. ``cmake --build build``
            is invoked with ``cwd=repo_path``.

    Returns:
        A :class:`BuildResult`. ``exit_code == 0`` on success or
        skipped; non-zero on cmake failure.
    """
    build_dir = repo_path / "build"
    if not build_dir.exists() or not build_dir.is_dir():
        return BuildResult(
            exit_code=0,
            duration_seconds=0.0,
            last_stderr_lines=[],
            notes="build directory not present; skipping",
        )

    start = time.monotonic()
    proc = _run_subprocess(
        ["cmake", "--build", "build"],
        cwd=repo_path,
    )
    duration = round(time.monotonic() - start, 3)

    return BuildResult(
        exit_code=proc.returncode,
        duration_seconds=duration,
        last_stderr_lines=_tail_lines(proc.stderr or "", _STDERR_TAIL_LINES),
        notes=None,
    )


def _git_head_sha(repo_path: Path) -> str:
    """Return the full SHA at ``HEAD`` of ``repo_path``.

    Used by :func:`docker_build` to derive the versioned tag
    ``lemonade:<sha>`` from the working copy's current HEAD.

    Raises:
        subprocess.CalledProcessError-like: bubbles the underlying
            ``git rev-parse`` stderr/stdout in a runtime error if the
            subprocess exits non-zero (caller decides what to do).
    """
    proc = subprocess.run(  # noqa: S603 -- controlled git call
        ["git", "rev-parse", "HEAD"],
        cwd=repo_path,
        capture_output=True,
        text=True,
        check=False,
    )
    if proc.returncode != 0:
        # Surface as a generic OSError-equivalent -- callers (tests,
        # orchestrator) treat this as Gate B failure.
        msg = (
            f"git rev-parse HEAD failed in {repo_path}: "
            f"{proc.stderr.strip() or proc.stdout.strip()}"
        )
        raise RuntimeError(msg)
    return proc.stdout.strip()


def docker_build(repo_path: Path) -> BuildResult:
    """Run Gate B's docker build (``docker build -t lemonade:<sha> .``).

    The versioned tag uses the SHA at ``HEAD`` of ``repo_path`` (via
    ``git rev-parse HEAD``). The build is invoked with ``cwd=repo_path``
    so the Docker context is the Fork root.

    Args:
        repo_path: The Fork's working-copy root.

    Returns:
        A :class:`BuildResult`. ``exit_code == 0`` on a successful
        docker build; non-zero on failure or if the git SHA cannot
        be resolved.
    """
    try:
        sha = _git_head_sha(repo_path)
    except RuntimeError as exc:
        return BuildResult(
            exit_code=1,
            duration_seconds=0.0,
            last_stderr_lines=[str(exc)],
            notes="git rev-parse HEAD failed",
        )

    start = time.monotonic()
    proc = _run_subprocess(
        ["docker", "build", "-t", f"lemonade:{sha}", "."],
        cwd=repo_path,
    )
    duration = round(time.monotonic() - start, 3)

    return BuildResult(
        exit_code=proc.returncode,
        duration_seconds=duration,
        last_stderr_lines=_tail_lines(proc.stderr or "", _STDERR_TAIL_LINES),
        notes=None,
    )


def binary_sanity(image: str) -> bool:
    """Run ``docker run --rm <image> lemond --help`` and return its success.

    This is the second half of Gate B: after ``docker_build`` produces
    ``lemonade:<sha>``, the agent sanity-checks the embedded ``lemond``
    binary by asking it for its own help text. A non-zero exit
    indicates the image is broken (binary missing, library
    unresolved, etc.) and the orchestrator treats that as Gate B
    failure.

    Args:
        image: The image tag (e.g. ``"lemonade:abc1234"``).

    Returns:
        ``True`` iff the docker run exits 0.
    """
    proc = _run_subprocess(
        ["docker", "run", "--rm", image, "lemond", "--help"],
        cwd=Path("."),
    )
    return proc.returncode == 0


__all__ = ["BuildResult", "binary_sanity", "docker_build", "host_build"]
