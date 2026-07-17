"""Tests for transient-LLM-error retry inside the resolver.

The resolver wraps every ``litellm.completion`` call in a retry loop
that catches only transient errors (``Timeout``, ``APIConnectionError``,
``RateLimitError``, ``ServiceUnavailableError``, ``InternalServerError``,
``BadGatewayError``). Non-transient errors (auth failure, bad request,
context-window exceeded) propagate immediately -- retrying them would
just waste the budget.

Regression target: previously, a single 10-minute ``litellm.Timeout``
escaped past ``_run_single_attempt`` (resolver/run.py), out of
``_resolve_conflicts`` (workflow.py), and out of ``_run_workflow_body``
entirely -- leaving the rebase mid-flight with no rollback and no
state.db row. The retry loop makes the resolver robust to flaky
network conditions without changing the success path.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any
from unittest.mock import patch

import pytest
from litellm.exceptions import (
    APIConnectionError,
    AuthenticationError,
    BadGatewayError,
    InternalServerError,
    RateLimitError,
    ServiceUnavailableError,
    Timeout,
)

from lemonade_updater.resolver.prompt import CommitInfo
from lemonade_updater.resolver.run import ResolutionConfig, run_resolution


class _StubToolRunner:
    """Minimal tool runner (unused in these tests; run_resolution still requires one)."""

    def read_file(self, args: Any) -> str:
        return ""

    def list_dir(self, args: Any) -> list[str]:
        return []

    def grep(self, args: Any) -> list[dict[str, Any]]:
        return []

    def git_log(self, args: Any) -> list[dict[str, Any]]:
        return []

    def git_diff(self, args: Any) -> str:
        return ""

    def git_blame(self, args: Any) -> list[dict[str, Any]]:
        return []


def _text_response(content: str) -> dict[str, Any]:
    return {
        "choices": [
            {
                "index": 0,
                "message": {"role": "assistant", "content": content},
                "finish_reason": "stop",
            }
        ]
    }


def _make_transient(exc_cls: type[Exception], message: str = "transient") -> Exception:
    """Build an instance of a transient litellm exception with sane kwargs.

    Different transient classes have different required positional
    argument orders -- this helper normalizes them so parametrized
    tests don't have to know each signature.
    """
    if exc_cls is Timeout:
        return exc_cls(message, model="x", llm_provider="minimax")  # type: ignore[arg-type]
    return exc_cls(message, llm_provider="minimax", model="x")  # type: ignore[arg-type]


@pytest.fixture
def fast_retry_config() -> ResolutionConfig:
    """ResolutionConfig with one attempt; relies on the inner retry for transient errors."""
    return ResolutionConfig(
        llm_model="gpt-4o-mini",
        tool_call_budget=10,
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


@pytest.fixture(autouse=True)
def _no_retry_sleep() -> Any:
    """Patch the resolver's sleep so transient-retry tests don't burn wall-clock.

    ``_completion_with_retry`` imports ``time`` lazily inside the
    function body, so we patch the global ``time.sleep`` instead of
    the resolver's local name.
    """
    import time as _time

    with patch.object(_time, "sleep") as sleep_mock:
        yield sleep_mock


def test_transient_timeout_is_retried_then_succeeds(
    tmp_path: Path,
    fast_retry_config: ResolutionConfig,
    commits: tuple[CommitInfo, CommitInfo],
    _no_retry_sleep: Any,
) -> None:
    """A Timeout raised twice in a row is retried; the 3rd attempt succeeds.

    Verifies: (a) the resolver catches Timeout, (b) retries up to the
    configured budget, (c) returns the text content when one attempt
    succeeds. litellm.completion should be invoked exactly 3 times.
    """
    conflicted_path = tmp_path / "Dockerfile"
    conflicted_path.write_text(
        "<<<<<<< HEAD\nfork\n=======\nupstream\n>>>>>>> a\n", encoding="utf-8"
    )
    hunk = conflicted_path.read_text(encoding="utf-8")
    upstream, fork = commits
    runner = _StubToolRunner()

    invocations = 0

    def _flaky(*_args: Any, **_kwargs: Any) -> dict[str, Any]:
        nonlocal invocations
        invocations += 1
        if invocations <= 2:
            raise _make_transient(Timeout, "connection timed out")
        return _text_response("resolved content\n")

    with patch("litellm.completion", side_effect=_flaky):
        content = run_resolution(
            config=fast_retry_config,
            conflicted_path=conflicted_path,
            conflict_hunk=hunk,
            commits_lookup=lambda _p: (upstream, fork),
            tool_runner=runner,  # type: ignore[arg-type]
        )

    assert content == "resolved content\n"
    assert invocations == 3, f"expected 3 litellm invocations, got {invocations}"
    # Two sleeps (between attempts 1-2 and 2-3).
    assert _no_retry_sleep.call_count == 2


def test_transient_exhaustion_reraises_last_exception(
    tmp_path: Path,
    fast_retry_config: ResolutionConfig,
    commits: tuple[CommitInfo, CommitInfo],
    _no_retry_sleep: Any,
) -> None:
    """If transient errors persist past the retry budget, the original exception re-raises.

    Verifies: the resolver does NOT swallow the exception and does NOT
    fall back to anything else -- the caller (``_resolve_conflicts``)
    sees the original ``Timeout`` so the rollback guard can route it
    into the failure path.
    """
    conflicted_path = tmp_path / "Dockerfile"
    conflicted_path.write_text("<<<<<<< HEAD\nx\n=======\ny\n>>>>>>> a\n", encoding="utf-8")
    hunk = conflicted_path.read_text(encoding="utf-8")
    upstream, fork = commits
    runner = _StubToolRunner()

    invocations = 0

    def _always_timeout(*_args: Any, **_kwargs: Any) -> dict[str, Any]:
        nonlocal invocations
        invocations += 1
        raise _make_transient(Timeout, f"timeout #{invocations}")

    with (
        patch("litellm.completion", side_effect=_always_timeout),
        pytest.raises(Timeout, match="timeout #4"),
    ):
        run_resolution(
            config=fast_retry_config,
            conflicted_path=conflicted_path,
            conflict_hunk=hunk,
            commits_lookup=lambda _p: (upstream, fork),
            tool_runner=runner,  # type: ignore[arg-type]
        )

    # 1 initial + 3 retries = 4 invocations.
    assert invocations == 4, f"expected 4 invocations, got {invocations}"


def test_non_transient_error_propagates_without_retry(
    tmp_path: Path,
    fast_retry_config: ResolutionConfig,
    commits: tuple[CommitInfo, CommitInfo],
    _no_retry_sleep: Any,
) -> None:
    """Non-transient errors (e.g. AuthenticationError) are NOT retried.

    Verifies: only the transient-error tuple triggers retry; an
    AuthenticationError (401) propagates on the first invocation.
    """
    conflicted_path = tmp_path / "Dockerfile"
    conflicted_path.write_text("<<<<<<< HEAD\nx\n=======\ny\n>>>>>>> a\n", encoding="utf-8")
    hunk = conflicted_path.read_text(encoding="utf-8")
    upstream, fork = commits
    runner = _StubToolRunner()

    invocations = 0

    def _auth_fail(*_args: Any, **_kwargs: Any) -> dict[str, Any]:
        nonlocal invocations
        invocations += 1
        raise AuthenticationError("invalid api key", llm_provider="minimax", model="x")

    with (
        patch("litellm.completion", side_effect=_auth_fail),
        pytest.raises(AuthenticationError),
    ):
        run_resolution(
            config=fast_retry_config,
            conflicted_path=conflicted_path,
            conflict_hunk=hunk,
            commits_lookup=lambda _p: (upstream, fork),
            tool_runner=runner,  # type: ignore[arg-type]
        )

    assert invocations == 1, "non-transient errors must not be retried"
    assert _no_retry_sleep.call_count == 0


@pytest.mark.parametrize(
    "exc_cls",
    [
        Timeout,
        APIConnectionError,
        RateLimitError,
        ServiceUnavailableError,
        InternalServerError,
        BadGatewayError,
    ],
)
def test_all_transient_exceptions_are_retried(
    tmp_path: Path,
    fast_retry_config: ResolutionConfig,
    commits: tuple[CommitInfo, CommitInfo],
    _no_retry_sleep: Any,
    exc_cls: type[Exception],
) -> None:
    """Every exception in the transient tuple is retried exactly once.

    Verifies the membership of ``_TRANSIENT_LLM_EXCEPTIONS`` directly:
    raise once, succeed on retry, assert 2 invocations.
    """
    conflicted_path = tmp_path / "Dockerfile"
    conflicted_path.write_text("<<<<<<< HEAD\nx\n=======\ny\n>>>>>>> a\n", encoding="utf-8")
    hunk = conflicted_path.read_text(encoding="utf-8")
    upstream, fork = commits
    runner = _StubToolRunner()

    invocations = 0

    def _fail_then_succeed(*_args: Any, **_kwargs: Any) -> dict[str, Any]:
        nonlocal invocations
        invocations += 1
        if invocations == 1:
            raise _make_transient(exc_cls)
        return _text_response("ok\n")

    with patch("litellm.completion", side_effect=_fail_then_succeed):
        content = run_resolution(
            config=fast_retry_config,
            conflicted_path=conflicted_path,
            conflict_hunk=hunk,
            commits_lookup=lambda _p: (upstream, fork),
            tool_runner=runner,  # type: ignore[arg-type]
        )

    assert content == "ok\n"
    assert invocations == 2
