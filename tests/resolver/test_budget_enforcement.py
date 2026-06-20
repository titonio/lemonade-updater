"""Tests for per-conflict tool-call budget enforcement.

The resolver's tool-call budget defaults to 15 per conflict. On the
16th call (i.e. once ``tool_calls_used == 15`` and the resolver is
about to issue the 16th), the resolver MUST raise
:class:`BudgetExhausted` BEFORE invoking ``litellm.completion``.

We mock ``litellm.completion`` to drive the loop deterministically.
The script for these tests is: always emit a single tool call, so the
loop counts one per iteration. After the budget is hit, the next
``run_resolution`` call must raise instead of invoking litellm again.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any
from unittest.mock import patch

import pytest

from lemonade_updater.errors import BudgetExhausted
from lemonade_updater.resolver.prompt import CommitInfo
from lemonade_updater.resolver.run import ResolutionConfig, run_resolution


class _StubToolRunner:
    """A minimal tool runner that satisfies the resolver's protocol.

    Each method returns a deterministic, JSON-serializable value.
    """

    def read_file(self, args: Any) -> str:
        return "stub content\n"

    def list_dir(self, args: Any) -> list[str]:
        return ["Dockerfile", "CMakeLists.txt"]

    def grep(self, args: Any) -> list[dict[str, Any]]:
        return [{"path": "Dockerfile", "line_number": 1, "line": "FROM ubuntu"}]

    def git_log(self, args: Any) -> list[dict[str, Any]]:
        return [
            {
                "sha": "deadbeef" * 5,
                "author": "Test <test@example.com>",
                "date": "2026-06-20T00:00:00+00:00",
                "subject": "stub commit",
            }
        ]

    def git_diff(self, args: Any) -> str:
        return "diff --git a/x b/x\n"

    def git_blame(self, args: Any) -> list[dict[str, Any]]:
        return [
            {
                "line_number": 1,
                "sha": "deadbeef" * 5,
                "author": "Test <test@example.com>",
                "line": "FROM ubuntu",
            }
        ]


def _one_tool_call_response(call_id: str) -> dict[str, Any]:
    """Build a litellm response that emits exactly one read_file tool call."""
    return {
        "choices": [
            {
                "index": 0,
                "message": {
                    "role": "assistant",
                    "tool_calls": [
                        {
                            "id": call_id,
                            "type": "function",
                            "function": {
                                "name": "read_file",
                                "arguments": '{"path": "/tmp/Dockerfile"}',
                            },
                        }
                    ],
                },
                "finish_reason": "tool_calls",
            }
        ]
    }


@pytest.fixture
def small_budget_config() -> ResolutionConfig:
    """A ResolutionConfig with a budget of 3 (for fast tests)."""
    return ResolutionConfig(
        llm_model="gpt-4o-mini",
        tool_call_budget=3,
        max_attempts=1,
    )


@pytest.fixture
def commits() -> tuple[CommitInfo, CommitInfo]:
    upstream = CommitInfo(
        sha="a" * 40,
        message="upstream: stub",
        author="Up <u@example.com>",
        diff_stats=" Dockerfile | 1 +\n",
    )
    fork = CommitInfo(
        sha="b" * 40,
        message="fork: stub",
        author="Fork <f@example.com>",
        diff_stats=" Dockerfile | 1 +\n",
    )
    return upstream, fork


def test_budget_enforcement_refuses_overflow(
    tmp_path: Path,
    small_budget_config: ResolutionConfig,
    commits: tuple[CommitInfo, CommitInfo],
) -> None:
    """The resolver refuses the (N+1)th tool call and raises BudgetExhausted.

    With ``tool_call_budget = 3`` and a script that always emits one
    tool call per response, the resolver should issue at most 3
    ``litellm.completion`` invocations. After the 3rd one, the budget
    is hit; the resolver must then raise ``BudgetExhausted`` instead
    of issuing a 4th call.
    """
    conflicted_path = tmp_path / "Dockerfile"
    conflicted_path.write_text(
        "<<<<<<< HEAD\nfork\n=======\nupstream\n>>>>>>> a\n", encoding="utf-8"
    )
    hunk = conflicted_path.read_text(encoding="utf-8")
    upstream, fork = commits

    def _commits_lookup(_path: Path) -> tuple[CommitInfo, CommitInfo]:
        return upstream, fork

    runner = _StubToolRunner()
    invocation_count = 0

    def _scripted_completion(*_args: Any, **_kwargs: Any) -> dict[str, Any]:
        nonlocal invocation_count
        invocation_count += 1
        return _one_tool_call_response(f"call_{invocation_count:03d}")

    with patch("litellm.completion", side_effect=_scripted_completion):
        with pytest.raises(BudgetExhausted):
            run_resolution(
                config=small_budget_config,
                conflicted_path=conflicted_path,
                conflict_hunk=hunk,
                commits_lookup=_commits_lookup,
                tool_runner=runner,  # type: ignore[arg-type]
            )

    assert invocation_count <= small_budget_config.tool_call_budget, (
        f"resolver issued {invocation_count} litellm calls but budget is "
        f"{small_budget_config.tool_call_budget}"
    )


def test_budget_exhausted_raised_when_responses_always_call_tools(
    tmp_path: Path,
    small_budget_config: ResolutionConfig,
    commits: tuple[CommitInfo, CommitInfo],
) -> None:
    """If the LLM never stops calling tools, the budget is what stops the loop."""
    conflicted_path = tmp_path / "Dockerfile"
    conflicted_path.write_text(
        "<<<<<<< HEAD\nfork\n=======\nupstream\n>>>>>>> a\n", encoding="utf-8"
    )
    hunk = conflicted_path.read_text(encoding="utf-8")
    upstream, fork = commits

    runner = _StubToolRunner()
    counter = 0

    def _completion(*_args: Any, **_kwargs: Any) -> dict[str, Any]:
        nonlocal counter
        counter += 1
        return _one_tool_call_response(f"call_{counter:03d}")

    with patch("litellm.completion", side_effect=_completion):
        with pytest.raises(BudgetExhausted):
            run_resolution(
                config=small_budget_config,
                conflicted_path=conflicted_path,
                conflict_hunk=hunk,
                commits_lookup=lambda _p: (upstream, fork),
                tool_runner=runner,  # type: ignore[arg-type]
            )

    assert counter <= small_budget_config.tool_call_budget
