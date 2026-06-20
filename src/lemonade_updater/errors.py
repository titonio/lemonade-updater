"""Typed exceptions raised by lemonade-updater.

These exceptions let callers (CLI, tests, future cron wrapper) react
to specific failure modes — missing config, git operation failure,
LLM conflict-resolution budget exhausted, a Verification gate failure,
or a failed Rollback after a Backup could not be restored.
"""

from __future__ import annotations

from pathlib import Path


class LemonadeError(Exception):
    """Base class for all lemonade-updater errors."""


class ConfigError(LemonadeError):
    """config.ini is missing, unreadable, or has missing/invalid keys.

    The Fork path or the Rebase branch could not be resolved. This is a
    hard error: the agent cannot run a Rebase without a valid config.
    """


class GitError(LemonadeError):
    """A git operation on the Fork failed (fetch, rebase, reset, etc.)."""


class RebaseConflict(LemonadeError):
    """A Rebase stopped with conflicts.

    The rebase is paused in the working copy; no commits have been
    resolved yet. The slice-006 happy path aborts the rebase on this
    signal; the slice-008 LLM resolver will instead drive the
    resolution attempt loop until the budget is exhausted.

    Attributes:
        conflicted_files: Absolute paths to the files with unresolved
            conflict markers at the time the Rebase paused.
    """

    def __init__(self, message: str, conflicted_files: list[Path] | None = None) -> None:
        super().__init__(message)
        self.conflicted_files: list[Path] = conflicted_files if conflicted_files is not None else []


class BudgetExhausted(LemonadeError):
    """The Conflict resolution budget for a single conflict was exhausted.

    Exhausting the budget triggers a whole-rebase abort, not a
    "skip and continue". See CONTEXT.md.
    """


class GateFailed(LemonadeError):
    """A Verification gate (A, B, or C) failed.

    Attributes:
        stage: Which gate failed ("A" host cmake build, "B" docker build,
            or "C" smoke test).
    """

    def __init__(self, stage: str) -> None:
        super().__init__(f"Verification gate {stage!r} failed")
        self.stage = stage


class RollbackFailed(LemonadeError):
    """The Rollback step failed to restore the previous Backup.

    This is the worst-case terminal state: neither the new build nor
    the previous Backup is reliably in place. Surface loudly.
    """


class DeployError(LemonadeError):
    """A ``docker compose`` deploy step failed.

    Raised by :mod:`lemonade_updater.deploy` when ``docker compose up``
    or ``docker compose down`` exits non-zero. The orchestrator treats
    this as a Gate C failure and triggers Rollback.
    """
