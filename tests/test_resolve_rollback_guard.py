"""Tests for the resolve-stage rollback guard in ``_run_workflow_body``.

CONTEXT.md (Verification gate / Rollback) requires that any failure at
any stage triggers a Rollback and a non-zero exit. Before this guard
existed, an uncaught exception inside ``_resolve_conflicts`` -- e.g.
a new litellm error class that wasn't in the ``(BudgetExhausted,
LlmError, GitError, RollbackFailed)`` tuple -- would escape the
entire ``_run_workflow_body`` function. The working copy was left
mid-rebase (``rebase-merge/``), ``state.db`` got no row for the run,
and the operator was on the hook for manual cleanup.

Regression targets (all observed in production in June 2026):

- ``litellm.Timeout`` after 600s -- escapes budget-exhausted path
- ``IsADirectoryError`` from ``read_file`` -- escapes resolver
  (fixed earlier; this guard catches any future recurrence)
- Any new exception class from a transitive dep

This guard wraps the ``_resolve_conflicts`` call site in
``_run_workflow_body`` with a try/except that:

1. Logs ``resolve_unhandled`` with the exception class + message.
2. Calls ``git_ops.abort_rebase`` (best-effort, logged on failure).
3. Records ``outcome=failed stage=resolve`` in ``state.db``.
4. Returns a ``RunOutcome(exit_code=1)`` through ``_finalize``.

It does NOT re-raise -- the caller must observe the non-zero exit
without the CLI crashing on an unhandled traceback.
"""

from __future__ import annotations

import sqlite3
import subprocess
from pathlib import Path
from typing import Any, cast
from unittest.mock import patch

from lemonade_updater.config import load_config


def _run_git(cwd: Path, *args: str) -> None:
    subprocess.run(["git", *args], cwd=cwd, check=True)


def _make_conflicting_repo(tmp_path: Path) -> tuple[Path, Path]:
    """Build a bare upstream + a fork whose branch will conflict on rebase.

    Returns ``(bare, fork)``. The fork is on a branch ``lemonade-fork``
    with one commit that conflicts with the upstream HEAD.
    """
    bare = tmp_path / "upstream.git"
    bare.mkdir()
    _run_git(bare, "init", "--quiet", "--bare", "--initial-branch=main")

    work = tmp_path / "_upstream_work"
    work.mkdir()
    _run_git(work, "init", "--quiet", "--initial-branch=main")
    _run_git(work, "config", "user.email", "fixture@example.com")
    _run_git(work, "config", "user.name", "Fixture")
    _run_git(work, "remote", "add", "origin", str(bare))
    (work / "conflict.txt").write_text("shared\n", encoding="utf-8")
    _run_git(work, "add", "-A")
    _run_git(work, "commit", "--quiet", "-m", "initial upstream")
    _run_git(work, "push", "--quiet", "origin", "main")

    fork = tmp_path / "fork"
    subprocess.run(
        ["git", "clone", "--quiet", str(bare), str(fork)],
        cwd=tmp_path,
        check=True,
    )
    _run_git(fork, "config", "user.email", "fixture@example.com")
    _run_git(fork, "config", "user.name", "Fork")
    _run_git(fork, "checkout", "--quiet", "-b", "lemonade-fork")
    (fork / "conflict.txt").write_text("fork change\n", encoding="utf-8")
    _run_git(fork, "add", "-A")
    _run_git(fork, "commit", "--quiet", "-m", "fork edit")

    (work / "conflict.txt").write_text("upstream change\n", encoding="utf-8")
    _run_git(work, "add", "-A")
    _run_git(work, "commit", "--quiet", "-m", "upstream edit")
    _run_git(work, "push", "--quiet", "origin", "main")

    return bare, fork


def _write_config(tmp_path: Path, *, repo_path: Path, db_path: Path) -> Path:
    cfg = tmp_path / "config.ini"
    cfg.write_text(
        "[lemonade.repo]\n"
        f"path = {repo_path}\n"
        "[lemonade.rebase]\n"
        "branch = lemonade-fork\n"
        "[llm]\n"
        "model = gpt-4o-mini\n",
        encoding="utf-8",
    )
    return cfg


def _latest_run_row(db_path: Path) -> tuple[Any, ...]:
    with sqlite3.connect(db_path) as conn:
        row = conn.execute(
            "SELECT outcome, failure_stage, notes FROM runs ORDER BY id DESC LIMIT 1"
        ).fetchone()
    assert row is not None, "no row written to state.db"
    return row


def test_resolve_unhandled_exception_triggers_rollback(
    tmp_path: Path,
) -> None:
    """An exception escaping _resolve_conflicts is caught by the guard.

    Verifies the regression for the litellm.Timeout / IsADirectoryError
    crashes: the orchestrator no longer leaves the repo mid-rebase with
    no Rollback and no state.db row. The exit code is 1, the stage is
    'resolve', and the row is recorded.
    """
    from lemonade_updater import workflow as _workflow
    from lemonade_updater.workflow import run_workflow

    _bare, fork = _make_conflicting_repo(tmp_path)
    db_path = tmp_path / "state.db"
    cfg_path = _write_config(tmp_path, repo_path=fork, db_path=db_path)
    config = load_config(cfg_path)

    abort_calls: list[Path] = []

    def _fake_resolve_conflicts(*_a: Any, **_kw: Any) -> tuple[bool, int, int, int, int]:
        # Simulate the production crash: raise an untyped exception
        # that is NOT in the (BudgetExhausted, LlmError, GitError,
        # RollbackFailed) tuple.
        raise RuntimeError("simulated resolver crash")

    def _tracking_abort(repo_path: Path) -> None:
        abort_calls.append(repo_path)

    real_run = subprocess.run

    def _passthrough(cmd: list[str], *a: Any, **kw: Any) -> Any:
        if cmd[:1] == ["docker"]:
            return subprocess.CompletedProcess(args=cmd, returncode=0, stdout="", stderr="")
        return cast(Any, real_run(cmd, *a, **kw))  # noqa: S603 -- controlled passthrough

    with (
        patch.object(_workflow, "_resolve_conflicts", side_effect=_fake_resolve_conflicts),
        patch.object(_workflow.git_ops, "abort_rebase", side_effect=_tracking_abort),
        patch("subprocess.run", side_effect=_passthrough),
    ):
        outcome = run_workflow(config, db_path)

    # The guard catches the exception and returns a clean failure.
    assert outcome.exit_code == 1
    assert outcome.outcome == "failed"
    assert outcome.failure_stage == "resolve"
    assert "simulated resolver crash" in (outcome.notes or "")
    assert "RuntimeError" in (outcome.notes or "")

    # abort_rebase was invoked exactly once with the fork path.
    assert abort_calls == [fork]

    # state.db has a row for this run.
    db_outcome, db_stage, db_notes = _latest_run_row(db_path)
    assert db_outcome == "failed"
    assert db_stage == "resolve"
    assert "simulated resolver crash" in (db_notes)


def test_resolve_guard_handles_abort_failure_gracefully(
    tmp_path: Path,
) -> None:
    """If abort_rebase itself fails, the DB row is still recorded.

    Belt-and-braces for the case where git is wedged or the rebase
    was already aborted by something else: the orchestrator must NOT
    crash on the abort failure. The DB row is the operator's lifeline
    to know what happened.
    """
    from lemonade_updater import workflow as _workflow
    from lemonade_updater.workflow import run_workflow

    _bare, fork = _make_conflicting_repo(tmp_path)
    db_path = tmp_path / "state.db"
    cfg_path = _write_config(tmp_path, repo_path=fork, db_path=db_path)
    config = load_config(cfg_path)

    def _fake_resolve_conflicts(*_a: Any, **_kw: Any) -> tuple[bool, int, int, int, int]:
        raise RuntimeError("primary crash")

    def _abort_raises(repo_path: Path) -> None:
        raise subprocess.CalledProcessError(128, ["git", "rebase", "--abort"])

    real_run = subprocess.run

    def _passthrough(cmd: list[str], *a: Any, **kw: Any) -> Any:
        if cmd[:1] == ["docker"]:
            return subprocess.CompletedProcess(args=cmd, returncode=0, stdout="", stderr="")
        return cast(Any, real_run(cmd, *a, **kw))  # noqa: S603 -- controlled passthrough

    with (
        patch.object(_workflow, "_resolve_conflicts", side_effect=_fake_resolve_conflicts),
        patch.object(_workflow.git_ops, "abort_rebase", side_effect=_abort_raises),
        patch("subprocess.run", side_effect=_passthrough),
    ):
        outcome = run_workflow(config, db_path)

    # Outcome is still recorded even when abort_rebase fails.
    assert outcome.exit_code == 1
    assert outcome.outcome == "failed"
    assert outcome.failure_stage == "resolve"

    db_outcome, db_stage, _db_notes = _latest_run_row(db_path)
    assert db_outcome == "failed"
    assert db_stage == "resolve"


def test_resolve_guard_does_not_swallow_keyboardinterrupt(
    tmp_path: Path,
) -> None:
    """KeyboardInterrupt (BaseException, not Exception) must still escape.

    The guard catches ``Exception`` (per ``BLE001``). KeyboardInterrupt
    and SystemExit inherit from BaseException -- they MUST propagate
    so the operator can Ctrl-C the process.
    """
    from lemonade_updater import workflow as _workflow
    from lemonade_updater.workflow import run_workflow

    _bare, fork = _make_conflicting_repo(tmp_path)
    db_path = tmp_path / "state.db"
    cfg_path = _write_config(tmp_path, repo_path=fork, db_path=db_path)
    config = load_config(cfg_path)

    def _fake_resolve_conflicts(*_a: Any, **_kw: Any) -> tuple[bool, int, int, int, int]:
        raise KeyboardInterrupt()

    abort_calls: list[Path] = []

    def _tracking_abort(repo_path: Path) -> None:
        abort_calls.append(repo_path)

    real_run = subprocess.run

    def _passthrough(cmd: list[str], *a: Any, **kw: Any) -> Any:
        if cmd[:1] == ["docker"]:
            return subprocess.CompletedProcess(args=cmd, returncode=0, stdout="", stderr="")
        return cast(Any, real_run(cmd, *a, **kw))  # noqa: S603 -- controlled passthrough

    with (
        patch.object(_workflow, "_resolve_conflicts", side_effect=_fake_resolve_conflicts),
        patch.object(_workflow.git_ops, "abort_rebase", side_effect=_tracking_abort),
        patch("subprocess.run", side_effect=_passthrough),
    ):
        with __import__("pytest").raises(KeyboardInterrupt):
            run_workflow(config, db_path)

    # KeyboardInterrupt propagated past the guard. abort_rebase is NOT
    # called -- we don't want to mask the user's intent to cancel.
    assert abort_calls == []
