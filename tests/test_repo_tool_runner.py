"""Tests for ``_RepoToolRunner`` (src/lemonade_updater/workflow.py).

The runner is the resolver's only window into the working copy. Every
method must return either data or an error STRING (never raise), so
that the resolver can surface the error to the LLM and the LLM can
recover on its next turn instead of the whole resolution attempt
crashing.

Regression target: previously ``read_file`` had no ``is_dir`` guard,
so an LLM hallucination like ``read_file(path=.../some/directory)``
raised ``IsADirectoryError`` out of the resolver, escaped past
``_resolve_conflicts``, and left the rebase mid-flight with no
rollback. See CONTEXT.md (Run, Resolution attempt) and the slice
issue filed alongside this test.
"""

from __future__ import annotations

from pathlib import Path

from lemonade_updater.resolver.tools import ReadFile
from lemonade_updater.workflow import _RepoToolRunner


def _make_repo(tmp_path: Path) -> tuple[Path, Path]:
    """Build a one-file repo at ``tmp_path/repo`` and return (repo, file)."""
    repo = tmp_path / "repo"
    repo.mkdir()
    target = repo / "CMakeLists.txt"
    target.write_text("project(fixture)\n", encoding="utf-8")
    return repo, target


def test_read_file_returns_file_contents(tmp_path: Path) -> None:
    repo, target = _make_repo(tmp_path)
    runner = _RepoToolRunner(repo)

    result = runner.read_file(ReadFile(path=str(target)))

    assert result == "project(fixture)\n"


def test_read_file_on_directory_returns_error_string(tmp_path: Path) -> None:
    """``read_file`` on a directory must return an error string, not raise.

    Regression for the IsADirectoryError crash that left rebase-merge/
    dangling after a hallucinated directory path reached the resolver.
    """
    repo, _ = _make_repo(tmp_path)
    subdir = repo / "src"
    subdir.mkdir()
    runner = _RepoToolRunner(repo)

    result = runner.read_file(ReadFile(path=str(subdir)))

    assert isinstance(result, str)
    assert result.startswith("error:")
    assert str(subdir) in result
    # The error must steer the LLM toward the right tool.
    assert "list_dir" in result


def test_read_file_on_nonexistent_path_returns_error_string(tmp_path: Path) -> None:
    """A missing file path returns an error string, not a FileNotFoundError."""
    repo, _ = _make_repo(tmp_path)
    runner = _RepoToolRunner(repo)

    result = runner.read_file(ReadFile(path=str(repo / "does_not_exist.txt")))

    assert isinstance(result, str)
    assert result.startswith("error:")


def test_read_file_outside_repo_returns_error_string(tmp_path: Path) -> None:
    """A path outside the repo root is rejected with an error string."""
    repo, _ = _make_repo(tmp_path)
    outside = tmp_path / "elsewhere.txt"
    outside.write_text("not in repo\n", encoding="utf-8")
    runner = _RepoToolRunner(repo)

    result = runner.read_file(ReadFile(path=str(outside)))

    assert isinstance(result, str)
    assert "outside repo" in result
