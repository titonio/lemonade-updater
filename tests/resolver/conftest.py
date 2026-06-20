"""Shared fixtures for resolver tests.

Centralizes the fixture conflict used by the prompt-assembly test so
test_prompt_assembly.py stays focused on assertions. Other tests can
re-use the helpers here too.
"""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

import pytest

from lemonade_updater.resolver.prompt import CommitInfo


@pytest.fixture
def fixture_conflict_text() -> str:
    """A realistic conflicted hunk with both sides present."""
    return (
        "<<<<<<< HEAD (fork)\n"
        "FROM ubuntu:24.04  # fork-custom-textual-overlap\n"
        "RUN apt-get update && apt-get upgrade -y  # fork-delete-vs-modify\n"
        "=======\n"
        "FROM ubuntu:24.04\n"
        "RUN apt-get update\n"
        ">>>>>>> upstream/main (abcd123)\n"
    )


@pytest.fixture
def fixture_upstream_commit() -> CommitInfo:
    """A realistic upstream commit metadata record."""
    return CommitInfo(
        sha="abcd1234abcd1234abcd1234abcd1234abcd1234",
        message="upstream: bump base image + tighten apt-get",
        author="Upstream Bot <upstream@example.com>",
        diff_stats=" Dockerfile | 4 ++--\n 1 file changed, 2 insertions(+), 2 deletions(-)",
    )


@pytest.fixture
def fixture_fork_commit() -> CommitInfo:
    """A realistic fork commit metadata record."""
    return CommitInfo(
        sha="feed5678feed5678feed5678feed5678feed5678",
        message="fork: tweak Dockerfile for custom layering",
        author="Kevin <kevin@example.com>",
        diff_stats=" Dockerfile | 4 ++--\n 1 file changed, 2 insertions(+), 2 deletions(-)",
    )


@pytest.fixture
def fixture_commits_callable(
    fixture_upstream_commit: CommitInfo, fixture_fork_commit: CommitInfo
) -> Callable[[Path], tuple[CommitInfo, CommitInfo]]:
    """A 1-arg callable returning ``(upstream, fork)`` commit metadata.

    Matches the signature ``resolver/run.py`` expects from the caller
    (the orchestrator passes a closure over the conflict context it
    already has).
    """

    def _lookup(_path: Path) -> tuple[CommitInfo, CommitInfo]:
        return fixture_upstream_commit, fixture_fork_commit

    return _lookup
