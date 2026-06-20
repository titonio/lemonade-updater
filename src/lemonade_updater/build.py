"""Host-side build primitives (Gate A) for lemonade-updater.

Per CONTEXT.md and the slice-008 spec, Gate A is the **host** build
(``cmake --build``) — a fast check that runs after conflict
resolution and before the slow docker-based Gate B (slice 009). Gate
A does NOT build an image, tag, or deploy anything; it just confirms
the resolved working tree still compiles.

Public surface:

- :class:`BuildResult` — Pydantic model carrying the result of one
  :func:`host_build` invocation: exit code, duration, last 50 lines
  of stderr, and a free-form ``notes`` field.
- :func:`host_build` — runs ``cmake --build build`` from the Fork's
  root. If the build directory is absent (the common case before
  the first cmake configure pass), the function returns a synthetic
  ``BuildResult(exit_code=0, notes="build directory not present;
  skipping")`` so the orchestrator can carry on without actually
  invoking cmake.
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


__all__ = ["BuildResult", "host_build"]
