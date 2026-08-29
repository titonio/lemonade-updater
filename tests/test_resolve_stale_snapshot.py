"""Regression tests for rebase-completion handling in the resolver loop.

Two related bugs caused ``run`` to abort with
``git rebase --continue failed: fatal: No rebase in progress?`` after
resolving several conflicts:

1. ``_resolve_conflicts`` iterated a SNAPSHOT of conflicted paths taken
   before the loop ran. An earlier iteration's ``git rebase --continue``
   can apply the current commit AND fast-forward cleanly through several
   more, either completing the rebase or landing on a new conflict in a
   different file. The remaining entries in the snapshot were then no
   longer conflicted; the loop nonetheless invoked the LLM on a clean
   file and called ``git rebase --continue`` with no rebase in progress,
   raising ``GitError`` and aborting the whole run.

2. ``_stage_and_continue`` treated ``git rebase --continue``'s "No
   rebase in progress?" stderr as a hard error instead of recognising
   that the rebase had already completed.

Fix (1) re-checks ``git_ops.conflicted_files`` before each iteration and
skips entries no longer in the unmerged set. Fix (2) makes
``_stage_and_continue`` return normally when the rebase is already done.
"""

from __future__ import annotations

import subprocess
from pathlib import Path
from unittest.mock import patch

from lemonade_updater import git_ops
from lemonade_updater.resolver.run import ResolutionConfig
from lemonade_updater.workflow import _resolve_conflicts, _stage_and_continue


def _git(repo: Path, *args: str) -> None:
    subprocess.run(["git", *args], cwd=repo, capture_output=True, text=True, check=True)


def _make_repo_with_commit(tmp_path: Path) -> Path:
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-q")
    _git(repo, "config", "user.email", "t@t")
    _git(repo, "config", "user.name", "t")
    (repo / "README.md").write_text("hello\n", encoding="utf-8")
    _git(repo, "add", "README.md")
    _git(repo, "commit", "-qm", "init")
    return repo


def test_stage_and_continue_treats_no_rebase_in_progress_as_success(tmp_path: Path) -> None:
    """``_stage_and_continue`` must not raise when the rebase already finished.

    Regression: previously this raised ``GitError("git rebase --continue
    failed: fatal: No rebase in progress?")``, aborting the run.
    """
    repo = _make_repo_with_commit(tmp_path)
    target = repo / "CMakeLists.txt"
    target.write_text("project(fixture)\n", encoding="utf-8")

    # No rebase is in progress. Resolving a stale entry should be a no-op,
    # not a crash.
    _stage_and_continue(repo, target, "project(fixture)\n")

    # The file was written; no rebase to continue, but no error either.
    assert target.read_text(encoding="utf-8") == "project(fixture)\n"


def test_resolve_conflicts_skips_stale_entries_not_in_live_conflict_set(
    tmp_path: Path,
) -> None:
    """``_resolve_conflicts`` must skip snapshot entries that are no longer conflicted.

    Regression: previously the loop iterated the stale snapshot, invoked
    the LLM on a clean file, and crashed ``git rebase --continue``. The
    fix re-checks ``conflicted_files`` before each iteration; an entry
    that is no longer unmerged is skipped without calling the LLM.
    """
    repo = _make_repo_with_commit(tmp_path)
    # No rebase in progress -> no conflicted files. Hand the resolver a
    # stale snapshot; it must skip every entry and never invoke the LLM.
    stale_paths = [repo / "CMakeLists.txt", repo / "src/foo.cpp"]
    for p in stale_paths:
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text("stale\n", encoding="utf-8")

    config = ResolutionConfig(llm_model="gpt-4o-mini")

    def _fail_if_called(*_a: object, **_kw: object) -> str:
        raise AssertionError("run_resolution must not be called for stale entries")

    with patch(
        "lemonade_updater.workflow.run_resolution",
        side_effect=_fail_if_called,
    ):
        ok, _rc, total, resolved, _calls = _resolve_conflicts(
            repo_path=repo,
            conflicted_paths=stale_paths,
            resolution_config=config,
        )

    assert ok is True
    assert total == 0
    assert resolved == 0


def test_resolve_conflicts_processes_entries_that_are_still_conflicted(
    tmp_path: Path,
) -> None:
    """A snapshot entry that IS still unmerged is resolved normally.

    Guards against the fix over-skipping: a file that re-conflicts across
    consecutive commits must still be processed.
    """
    repo = _make_repo_with_commit(tmp_path)
    # Build a real conflict: divergent branches touching the same file.
    _git(repo, "checkout", "-b", "fork")
    (repo / "f.txt").write_text("fork\n", encoding="utf-8")
    _git(repo, "add", "f.txt")
    _git(repo, "commit", "-qm", "fork change")
    _git(repo, "checkout", "master")
    (repo / "f.txt").write_text("master\n", encoding="utf-8")
    _git(repo, "add", "f.txt")
    _git(repo, "commit", "-qm", "master change")
    _git(repo, "checkout", "fork")
    # Rebase fork onto master -> conflict on f.txt.
    proc = subprocess.run(
        ["git", "rebase", "master"],
        cwd=repo,
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode != 0, "expected a conflict during rebase setup"
    conflicted = git_ops.conflicted_files(repo)
    assert conflicted, "expected at least one conflicted file"

    config = ResolutionConfig(llm_model="gpt-4o-mini")

    def _fake_resolve(*_a: object, **_kw: object) -> str:
        return "resolved\n"

    with patch(
        "lemonade_updater.workflow.run_resolution",
        side_effect=_fake_resolve,
    ):
        ok, _rc, total, resolved, _calls = _resolve_conflicts(
            repo_path=repo,
            conflicted_paths=conflicted,
            resolution_config=config,
        )

    assert ok is True
    assert total == 1
    assert resolved == 1
