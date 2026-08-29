"""Tests for mechanical resolution of generated backend-boilerplate artifacts.

Generated artifacts (README.md, docs/assets/models.js, ...) are derived from
the C++ backend descriptors by docs/tools/gen_backend_boilerplate.py. The
resolver must NEVER hand them to the LLM (the whole-file prompt can exceed
the model context window); it takes upstream's side and lets the
post-Gate-A regeneration step re-derive the fork's content.
"""

from __future__ import annotations

import subprocess
from pathlib import Path
from unittest.mock import patch

from lemonade_updater import git_ops
from lemonade_updater.resolver.run import ResolutionConfig
from lemonade_updater.workflow import _resolve_conflicts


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


def test_generated_artifact_resolved_without_llm(tmp_path: Path) -> None:
    """A conflict in a generated artifact is resolved by taking theirs."""
    repo = _make_repo_with_commit(tmp_path)
    _git(repo, "checkout", "-b", "fork")
    (repo / "README.md").write_text("fork readme\n", encoding="utf-8")
    _git(repo, "add", "README.md")
    _git(repo, "commit", "-qm", "fork change")
    _git(repo, "checkout", "master")
    (repo / "README.md").write_text("upstream readme\n", encoding="utf-8")
    _git(repo, "add", "README.md")
    _git(repo, "commit", "-qm", "upstream change")
    _git(repo, "checkout", "fork")
    proc = subprocess.run(
        ["git", "rebase", "master"],
        cwd=repo,
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode != 0
    conflicted = git_ops.conflicted_files(repo)
    assert conflicted

    config = ResolutionConfig(llm_model="gpt-4o-mini")

    def _fail_if_called(*_a: object, **_kw: object) -> str:
        raise AssertionError("run_resolution must not be called for generated artifacts")

    with (
        patch("lemonade_updater.workflow.run_resolution", side_effect=_fail_if_called),
    ):
        ok, _rc, total, resolved_by_llm, _calls = _resolve_conflicts(
            repo_path=repo,
            conflicted_paths=conflicted,
            resolution_config=config,
        )

    assert ok is True
    assert total == 1
    assert resolved_by_llm == 0
    # The rebase completed with upstream's side of the generated file.
    assert (repo / "README.md").read_text(encoding="utf-8") == "upstream readme\n"
    status = subprocess.run(
        ["git", "status", "--porcelain"],
        cwd=repo,
        capture_output=True,
        text=True,
        check=True,
    )
    assert not status.stdout.strip(), "rebase must be complete"
