"""Tests for resolver retry semantics (Gate A feedback).

The orchestrator, not the resolver, decides when a Gate A failure
should trigger a retry: it re-invokes ``run_resolution`` with the
fix-up prompt. The resolver's job on each invocation is:

1. On the first attempt: use the base messages as-is.
2. On retries (``attempt_idx > 0`` and ``fix_up_prompt`` provided):
   append a user message containing the fix-up instruction.
3. After ``max_attempts`` failed attempts (where each attempt ended
   in ``MalformedLlmResponse``), raise ``LlmError`` so the
   orchestrator can abort.

These tests mock ``litellm.completion`` so we can drive each attempt
deterministically and observe the messages sent.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any
from unittest.mock import patch

import pytest

from lemonade_updater.resolver.errors import LlmError
from lemonade_updater.resolver.prompt import CommitInfo
from lemonade_updater.resolver.run import ResolutionConfig, run_resolution


class _StubToolRunner:
    """Minimal tool runner -- returns deterministic, JSON-serializable values."""

    def read_file(self, args: Any) -> str:
        return "stub\n"

    def list_dir(self, args: Any) -> list[str]:
        return ["Dockerfile"]

    def grep(self, args: Any) -> list[dict[str, Any]]:
        return []

    def git_log(self, args: Any) -> list[dict[str, Any]]:
        return []

    def git_diff(self, args: Any) -> str:
        return ""

    def git_blame(self, args: Any) -> list[dict[str, Any]]:
        return []


def _completed_response(text: str) -> dict[str, Any]:
    return {
        "choices": [
            {
                "index": 0,
                "message": {"role": "assistant", "content": text},
                "finish_reason": "stop",
            }
        ]
    }


def _malformed_response() -> dict[str, Any]:
    """A response missing ``choices`` -- triggers MalformedLlmResponse."""
    return {"id": "chatcmpl-bad"}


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


@pytest.fixture
def conflicted_setup(tmp_path: Path, commits: tuple[CommitInfo, CommitInfo]):
    conflicted_path = tmp_path / "Dockerfile"
    conflicted_path.write_text(
        "<<<<<<< HEAD\nfork\n=======\nupstream\n>>>>>>> a\n", encoding="utf-8"
    )
    hunk = conflicted_path.read_text(encoding="utf-8")
    upstream, fork = commits

    def _lookup(_path: Path) -> tuple[CommitInfo, CommitInfo]:
        return upstream, fork

    return conflicted_path, hunk, _lookup


def test_retry_with_fixup_prompt_appends_user_message(
    conflicted_setup: tuple[Path, str, Any],
) -> None:
    """On retry with fix_up_prompt, the user message is appended once."""
    conflicted_path, hunk, lookup = conflicted_setup
    config = ResolutionConfig(llm_model="gpt-4o-mini", tool_call_budget=3, max_attempts=3)
    runner = _StubToolRunner()

    # First attempt: malformed. Second attempt: clean text reply.
    responses = iter([_malformed_response(), _completed_response("RESOLVED")])
    captured_messages: list[list[dict[str, Any]]] = []

    def _completion(*_args: Any, **kwargs: Any) -> dict[str, Any]:
        captured_messages.append(list(kwargs["messages"]))
        return next(responses)

    fix_up = "Gate A failed: 'undefined symbol foo'. Please fix imports."

    with patch("litellm.completion", side_effect=_completion):
        result = run_resolution(
            config=config,
            conflicted_path=conflicted_path,
            conflict_hunk=hunk,
            commits_lookup=lookup,
            tool_runner=runner,  # type: ignore[arg-type]
            fix_up_prompt=fix_up,
        )

    assert result == "RESOLVED"
    # First attempt saw only the base messages (no fix-up yet).
    assert len(captured_messages) == 2
    base_messages = captured_messages[0]
    retry_messages = captured_messages[1]
    # Retry contains base messages plus the fix-up user message.
    assert len(retry_messages) == len(base_messages) + 1
    fixup_msg = retry_messages[-1]
    assert fixup_msg["role"] == "user"
    assert "Gate A failed" in fixup_msg["content"]
    assert fix_up in fixup_msg["content"]


def test_exhausted_attempts_raises_llm_error(
    conflicted_setup: tuple[Path, str, Any],
) -> None:
    """After max_attempts malformed responses, the resolver raises LlmError."""
    conflicted_path, hunk, lookup = conflicted_setup
    config = ResolutionConfig(llm_model="gpt-4o-mini", tool_call_budget=3, max_attempts=3)
    runner = _StubToolRunner()

    def _completion(*_args: Any, **_kwargs: Any) -> dict[str, Any]:
        return _malformed_response()

    with patch("litellm.completion", side_effect=_completion):
        with pytest.raises(LlmError):
            run_resolution(
                config=config,
                conflicted_path=conflicted_path,
                conflict_hunk=hunk,
                commits_lookup=lookup,
                tool_runner=runner,  # type: ignore[arg-type]
                fix_up_prompt="please try again",
            )


def test_no_fixup_prompt_on_first_attempt(
    conflicted_setup: tuple[Path, str, Any],
) -> None:
    """Without a fix_up_prompt, retries do not append a fix-up user message."""
    conflicted_path, hunk, lookup = conflicted_setup
    config = ResolutionConfig(llm_model="gpt-4o-mini", tool_call_budget=3, max_attempts=3)
    runner = _StubToolRunner()

    responses = iter([_malformed_response(), _completed_response("DONE")])
    captured_messages: list[list[dict[str, Any]]] = []

    def _completion(*_args: Any, **kwargs: Any) -> dict[str, Any]:
        captured_messages.append(list(kwargs["messages"]))
        return next(responses)

    with patch("litellm.completion", side_effect=_completion):
        run_resolution(
            config=config,
            conflicted_path=conflicted_path,
            conflict_hunk=hunk,
            commits_lookup=lookup,
            tool_runner=runner,  # type: ignore[arg-type]
        )

    assert len(captured_messages) == 2
    # Retry has the same message count as the base -- no fix-up appended.
    assert len(captured_messages[1]) == len(captured_messages[0])


def test_clean_exit_on_first_attempt(
    conflicted_setup: tuple[Path, str, Any],
) -> None:
    """If the first attempt returns a clean text reply, the loop exits without retries."""
    conflicted_path, hunk, lookup = conflicted_setup
    config = ResolutionConfig(llm_model="gpt-4o-mini", tool_call_budget=3, max_attempts=3)
    runner = _StubToolRunner()

    call_count = 0

    def _completion(*_args: Any, **_kwargs: Any) -> dict[str, Any]:
        nonlocal call_count
        call_count += 1
        return _completed_response("FIRST TRY")

    with patch("litellm.completion", side_effect=_completion):
        result = run_resolution(
            config=config,
            conflicted_path=conflicted_path,
            conflict_hunk=hunk,
            commits_lookup=lookup,
            tool_runner=runner,  # type: ignore[arg-type]
        )

    assert result == "FIRST TRY"
    assert call_count == 1
