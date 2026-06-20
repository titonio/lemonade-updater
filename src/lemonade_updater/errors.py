"""Typed exceptions raised by lemonade-updater.

These exceptions let callers (CLI, tests, future cron wrapper) react
to specific failure modes — missing config, git operation failure,
LLM conflict-resolution budget exhausted, a Verification gate failure,
or a failed Rollback after a Backup could not be restored.
"""

from __future__ import annotations


class LemonadeError(Exception):
    """Base class for all lemonade-updater errors."""


class ConfigError(LemonadeError):
    """config.ini is missing, unreadable, or has missing/invalid keys.

    The Fork path or the Rebase branch could not be resolved. This is a
    hard error: the agent cannot run a Rebase without a valid config.
    """


class GitError(LemonadeError):
    """A git operation on the Fork failed (fetch, rebase, reset, etc.)."""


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
