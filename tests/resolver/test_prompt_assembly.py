"""Tests for resolver/prompt.py -- base-context assembly."""

from __future__ import annotations

from pathlib import Path

from lemonade_updater.resolver.prompt import CommitInfo, assemble_base_context
from lemonade_updater.resolver.tools import tool_registry


def test_assemble_base_context_contains_conflict_hunk(
    tmp_path: Path,
    fixture_conflict_text: str,
    fixture_upstream_commit: CommitInfo,
    fixture_fork_commit: CommitInfo,
) -> None:
    """The conflicted hunk text is present verbatim in the base context."""
    conflicted_path = tmp_path / "Dockerfile"
    conflicted_path.write_text(
        "<<<<<<< HEAD\nfork\n=======\nupstream\n>>>>>>> abcd\n",
        encoding="utf-8",
    )

    ctx, _tools = assemble_base_context(
        conflicted_path=conflicted_path,
        conflict_hunk=fixture_conflict_text,
        upstream=fixture_upstream_commit,
        fork=fixture_fork_commit,
    )

    assert fixture_conflict_text in ctx.conflict_hunk


def test_assemble_base_context_contains_both_commit_messages(
    tmp_path: Path,
    fixture_conflict_text: str,
    fixture_upstream_commit: CommitInfo,
    fixture_fork_commit: CommitInfo,
) -> None:
    """The base context contains both upstream and fork commit metadata."""
    conflicted_path = tmp_path / "Dockerfile"

    ctx, _tools = assemble_base_context(
        conflicted_path=conflicted_path,
        conflict_hunk=fixture_conflict_text,
        upstream=fixture_upstream_commit,
        fork=fixture_fork_commit,
    )

    upstream_sha: str = fixture_upstream_commit.sha
    fork_sha: str = fixture_fork_commit.sha
    assert ctx.upstream.message == "upstream: bump base image + tighten apt-get"
    assert ctx.upstream.sha == upstream_sha
    assert ctx.fork.message == "fork: tweak Dockerfile for custom layering"
    assert ctx.fork.sha == fork_sha
    # Diff stats carried through unchanged
    assert "1 file changed" in ctx.upstream.diff_stats
    assert "1 file changed" in ctx.fork.diff_stats


def test_assemble_base_context_carries_conflicted_path(
    tmp_path: Path,
    fixture_conflict_text: str,
    fixture_upstream_commit: CommitInfo,
    fixture_fork_commit: CommitInfo,
) -> None:
    """The base context records which file is in conflict."""
    conflicted_path = tmp_path / "src" / "Dockerfile"
    conflicted_path.parent.mkdir(parents=True, exist_ok=True)
    conflicted_path.write_text(fixture_conflict_text, encoding="utf-8")

    ctx, _tools = assemble_base_context(
        conflicted_path=conflicted_path,
        conflict_hunk=fixture_conflict_text,
        upstream=fixture_upstream_commit,
        fork=fixture_fork_commit,
    )

    assert ctx.conflicted_path == conflicted_path


def test_assemble_base_context_returns_six_tool_schemas(
    tmp_path: Path,
    fixture_conflict_text: str,
    fixture_upstream_commit: CommitInfo,
    fixture_fork_commit: CommitInfo,
) -> None:
    """The returned tool list matches the closed registry of six tools."""
    conflicted_path = tmp_path / "Dockerfile"
    conflicted_path.write_text(fixture_conflict_text, encoding="utf-8")

    _ctx, tools = assemble_base_context(
        conflicted_path=conflicted_path,
        conflict_hunk=fixture_conflict_text,
        upstream=fixture_upstream_commit,
        fork=fixture_fork_commit,
    )

    names = sorted(tool.name for tool in tools)
    registry_names = sorted(t.name for t in tool_registry())
    assert names == registry_names
    assert len(tools) == 6


def test_assemble_base_context_messages_list_is_non_empty(
    tmp_path: Path,
    fixture_conflict_text: str,
    fixture_upstream_commit: CommitInfo,
    fixture_fork_commit: CommitInfo,
) -> None:
    """A ready-to-send message list is provided alongside the context."""
    conflicted_path = tmp_path / "Dockerfile"
    conflicted_path.write_text(fixture_conflict_text, encoding="utf-8")

    ctx, _tools = assemble_base_context(
        conflicted_path=conflicted_path,
        conflict_hunk=fixture_conflict_text,
        upstream=fixture_upstream_commit,
        fork=fixture_fork_commit,
    )

    # At minimum: a system message + one user message with the context.
    assert len(ctx.messages) >= 2
    # The system message identifies the resolver's role.
    assert any(m["role"] == "system" for m in ctx.messages)
    # The user message carries the hunk.
    user_text = " ".join(m["content"] for m in ctx.messages if m["role"] == "user")
    assert fixture_conflict_text in user_text
