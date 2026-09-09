"""Resolution-attempt orchestration.

The resolver iterates the prompt/tool-call loop:

    prompt → litellm → tool call(s) → tool result(s) → prompt → ...

and enforces two budgets:

- ``tool_call_budget`` -- max tool calls per conflict (default 15).
  The 16th call raises :class:`BudgetExhausted` before litellm is
  invoked.
- ``max_attempts`` -- max retries on Gate A failure (default 3: 1
  initial + 2 retries). Each attempt may invoke ``litellm.completion``
  up to ``tool_call_budget`` times. After ``max_attempts`` failed
  attempts, this function raises :class:`LlmError` so the
  orchestrator can abort the whole rebase.

The orchestrator is responsible for:

- Reading the resolved file contents from the return value and writing
  it to disk.
- Running Gate A (host cmake build) after the resolver returns.
- Passing a fix-up prompt via ``fix_up_prompt`` on retries.
- Calling ``abort_rebase`` when ``LlmError`` is raised.

Per ADR-0001, this module never invokes a shell tool -- it dispatches
only the six read-only tools defined in :mod:`lemonade_updater.resolver.tools`.
"""

from __future__ import annotations

import logging
import re
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

import litellm
from litellm.exceptions import (
    APIConnectionError,
    BadGatewayError,
    InternalServerError,
    RateLimitError,
    ServiceUnavailableError,
    Timeout,
)
from pydantic import BaseModel, ConfigDict, Field

from lemonade_updater.errors import BudgetExhausted
from lemonade_updater.resolver.client import (
    MalformedLlmResponse,
    ToolRunner,
    dispatch_tool_call,
    parse_response,
)
from lemonade_updater.resolver.errors import LlmError, ToolNotAllowed
from lemonade_updater.resolver.prompt import CommitInfo, assemble_base_context
from lemonade_updater.resolver.tools import tool_registry

logger = logging.getLogger(__name__)

CommitsLookup = Callable[[Path], tuple[CommitInfo, CommitInfo]]

_TRANSIENT_EXCEPTIONS = (
    Timeout,
    APIConnectionError,
    RateLimitError,
    ServiceUnavailableError,
    InternalServerError,
    BadGatewayError,
)
_TRANSIENT_RETRIES = 3
_RATE_LIMIT_SLEEP_SECONDS = 20 * 60


def _completion_with_retry(completion_kwargs: dict[str, Any]) -> Any:
    """Call ``litellm.completion``, retrying transient errors.

    Retries up to ``_TRANSIENT_RETRIES`` times with exponential backoff
    (capped at 60s so long retry chains don't stall the run for hours).
    Non-transient errors (auth, bad request, context-window exceeded)
    propagate immediately. When the retry budget is exhausted the last
    exception re-raises so the caller's rollback guard sees it.
    """
    for attempt in range(1 + _TRANSIENT_RETRIES):
        try:
            return litellm.completion(  # type: ignore[reportUnknownMemberType]
                **completion_kwargs,
            )
        except RateLimitError:
            # Provider usage limits (e.g. "5-hour usage limit reached")
            # reset on a wall-clock window, typically 15-60 min. Short
            # exponential backoff can never outlast that, so wait it out.
            if attempt == _TRANSIENT_RETRIES:
                raise
            time.sleep(_RATE_LIMIT_SLEEP_SECONDS)
        except _TRANSIENT_EXCEPTIONS:
            if attempt == _TRANSIENT_RETRIES:
                raise
            time.sleep(min(60.0, float(2**attempt)))


class ResolutionConfig(BaseModel):
    """Static configuration for one resolution attempt.

    Attributes:
        llm_model: Model name passed to ``litellm.completion`` as
            ``model=...`` (e.g. ``"gpt-4o-mini"``).
        llm_api_key: Optional API key passed to ``litellm.completion``
            as ``api_key=...``. When ``None`` litellm falls back to
            its own env-var lookups (``OPENAI_API_KEY``,
            ``MINIMAX_API_KEY``, etc.).
        llm_api_base: Optional base URL passed to ``litellm.completion``
            as ``api_base=...``. When ``None`` litellm uses the provider
            default.
        tool_call_budget: Max tool calls per conflict attempt.
            Defaults to 15 per CONTEXT.md.
        max_attempts: Max attempts (1 initial + retries) on Gate A
            failure. Defaults to 3 per the slice-007 spec.
    """

    model_config = ConfigDict(frozen=True)

    llm_model: str = Field(description="Model name for litellm.completion.")
    llm_api_key: str | None = Field(
        default=None,
        description="API key for litellm.completion; None lets litellm use env vars.",
    )
    llm_api_base: str | None = Field(
        default=None,
        description="Base URL for litellm.completion; None uses the provider default.",
    )
    llm_timeout: int = Field(
        default=600,
        description="Per-request timeout in seconds for litellm.completion.",
    )
    fallback_model: str | None = Field(
        default=None,
        description="Fallback model name to use when primary model fails completely.",
    )
    fallback_api_key: str | None = Field(
        default=None,
        description="API key for the fallback model; None lets litellm use env vars.",
    )
    fallback_api_base: str | None = Field(
        default=None,
        description="Base URL for the fallback model; None uses the provider default.",
    )
    tool_call_budget: int = Field(
        default=15,
        description="Maximum tool calls per conflict attempt (default 15 per CONTEXT.md).",
    )
    max_attempts: int = Field(
        default=3,
        description="Maximum attempts (1 initial + retries) per conflict (default 3).",
    )


def _build_tool_payloads() -> list[dict[str, Any]]:
    """Build the litellm/OpenAI-style ``tools`` payload from the registry."""
    payloads: list[dict[str, Any]] = []
    for tool in tool_registry():
        payloads.append(
            {
                "type": "function",
                "function": {
                    "name": tool.name,
                    "description": tool.description,
                    "parameters": tool.parameters,
                },
            }
        )
    return payloads


_FENCE_RE = re.compile(r"^```(?:\w*)\s*\n?(.*?)\n?```$", re.DOTALL)
_TRAILING_FENCE_RE = re.compile(r"\n?```\s*$")
_DELIMITER_RE = re.compile(r"^[\s=<>*-]*FILE_START[\s=<>*-]*\n", re.MULTILINE)


def _strip_markdown_fences(content: str) -> str:
    """Remove LLM preamble/code fences from resolved content.

    Handles four patterns that LLMs tend to produce:
    1. Full markdown fences: `` ```json\\n...\\n``` ``
    2. ``===FILE_START===`` delimiter: strips everything before it
    3. Trailing-only fence: strips closing `` ``` `` at end of content
    4. Pass-through: returns content unchanged if no patterns match
    """
    stripped = content.strip()
    m = _FENCE_RE.match(stripped)
    if m:
        return m.group(1).strip() + "\n"
    m = None
    for m_ in _DELIMITER_RE.finditer(content):
        m = m_
    if m:
        cleaned = content[m.end() :]
        return _TRAILING_FENCE_RE.sub("", cleaned).strip() + "\n"
    # Only strip trailing fence if one exists; preserve original otherwise
    cleaned = _TRAILING_FENCE_RE.sub("", content)
    if cleaned != content:
        return cleaned.strip() + "\n"
    return content


def _run_single_attempt(
    *,
    config: ResolutionConfig,
    conflicted_path: Path,
    conflict_hunk: str,
    commits_lookup: CommitsLookup,
    tool_runner: ToolRunner,
    messages: list[dict[str, Any]],
    tool_calls_used: int,
) -> tuple[str, int]:
    """Run one attempt of the prompt/tool loop, starting from the given state.

    Returns the assistant's final text content and the updated
    tool-call counter.
    """
    tools_payload = _build_tool_payloads()
    local_messages = list(messages)
    local_calls = tool_calls_used

    while True:
        if local_calls >= config.tool_call_budget:
            raise BudgetExhausted(
                f"tool-call budget ({config.tool_call_budget}) exhausted for {conflicted_path}"
            )

        completion_kwargs: dict[str, Any] = {
            "model": config.llm_model,
            "messages": local_messages,
            "tools": tools_payload,
        }
        if config.llm_api_key:
            completion_kwargs["api_key"] = config.llm_api_key
        if config.llm_api_base:
            completion_kwargs["api_base"] = config.llm_api_base
        completion_kwargs["timeout"] = config.llm_timeout

        response = _completion_with_retry(completion_kwargs)
        state = parse_response(response)

        if not state.tool_calls:
            # Pure-text response -- this is the resolved file contents.
            return _strip_markdown_fences(state.content or ""), local_calls

        # Dispatch every tool call in this response, append the results,
        # and loop. Each call counts against the budget.
        local_messages.append(_assistant_message_from_state(state))
        for call in state.tool_calls:
            local_calls += 1
            try:
                result = dispatch_tool_call(call, tool_runner)
            except ToolNotAllowed as exc:
                # The LLM emitted a name that bypassed the closed registry
                # (e.g. an opencode-trained model that knows ``bash``).
                # Feed the rejection back so the LLM can self-correct.
                local_messages.append(
                    _tool_result_message(
                        call.id,
                        call.name,
                        {
                            "error": (
                                f"Tool {exc.name!r} is not available. "
                                f"Only the read-only tools provided in the "
                                f"function list are allowed. Use them instead "
                                f"(e.g. read_file, grep, git_log, etc.)."
                            )
                        },
                    )
                )
                continue
            local_messages.append(_tool_result_message(call.id, call.name, result))

        # Loop continues -- the budget check at the top is the gate.


def _assistant_message_from_state(state: Any) -> dict[str, Any]:
    """Serialize an AssistantState back to a chat message for the next turn."""
    msg: dict[str, Any] = {"role": "assistant"}
    if state.content is not None:
        msg["content"] = state.content
    if state.tool_calls:
        msg["tool_calls"] = [
            {
                "id": c.id,
                "type": "function",
                "function": {
                    "name": c.name,
                    "arguments": _dump_args(c.arguments),
                },
            }
            for c in state.tool_calls
        ]
    return msg


def _dump_args(args: dict[str, Any]) -> str:
    """Serialize arguments back to JSON for the message log."""
    import json

    return json.dumps(args, separators=(",", ":"), sort_keys=True)


def _tool_result_message(call_id: str, name: str, result: dict[str, Any]) -> dict[str, Any]:
    """Build the ``role='tool'`` message that delivers a tool result to the LLM."""
    import json

    return {
        "role": "tool",
        "tool_call_id": call_id,
        "name": name,
        "content": json.dumps(result, separators=(",", ":"), sort_keys=True),
    }


def run_resolution(
    *,
    config: ResolutionConfig,
    conflicted_path: Path,
    conflict_hunk: str,
    commits_lookup: CommitsLookup,
    tool_runner: ToolRunner,
    fix_up_prompt: str | None = None,
) -> str:
    """Run the full resolution loop for one conflict (1+ attempts).

    Args:
        config: Per-run static configuration.
        conflicted_path: Absolute path to the file in conflict.
        conflict_hunk: The conflicted hunk(s) verbatim.
        commits_lookup: Callable returning ``(upstream_commit, fork_commit)``
            for the supplied path.
        tool_runner: An object implementing the six ``read_file``/
            ``list_dir``/etc. methods (see
            :class:`lemonade_updater.resolver.client._ToolRunner`).
        fix_up_prompt: Optional text appended to the user message on
            attempts after the first. Used by the orchestrator to
            relay the Gate A failure to the LLM ("your previous
            resolution failed to build: ...").

    Returns:
        The resolved file contents as a single string. The orchestrator
        is responsible for writing this to disk.

    Raises:
        BudgetExhausted: The per-attempt tool-call budget was hit.
        LlmError: The resolver exhausted all model attempts (primary +
            optional fallback) without producing a clean exit, OR the
            LLM invoked a non-allowed tool name, OR a litellm response
            was malformed.
    """
    upstream, fork = commits_lookup(conflicted_path)
    base_context, _tools = assemble_base_context(
        conflicted_path=conflicted_path,
        conflict_hunk=conflict_hunk,
        upstream=upstream,
        fork=fork,
    )

    last_error: Exception | None = None

    # Try primary model first, then fallback if configured.
    primary_used = True
    for attempt_idx in range(config.max_attempts):
        # Start each attempt from the base messages so retry state
        # doesn't leak across attempts (other than the fix-up prompt).
        messages = [dict(m) for m in base_context.messages]
        if fix_up_prompt and attempt_idx > 0:
            messages.append(
                {
                    "role": "user",
                    "content": (
                        f"Your previous resolution failed the build. "
                        f"Here is the fix-up instruction:\n\n{fix_up_prompt}"
                    ),
                }
            )

        try:
            content, _final_calls = _run_single_attempt(
                config=config,
                conflicted_path=conflicted_path,
                conflict_hunk=conflict_hunk,
                commits_lookup=commits_lookup,
                tool_runner=tool_runner,
                messages=messages,
                tool_calls_used=0,
            )
        except BudgetExhausted:
            # Budget exhaustion is per-conflict and is NOT retried --
            # exhausting the budget is itself a terminal condition
            # (CONTEXT.md: "Exhausting the budget triggers a
            # whole-rebase abort"). Re-raise immediately so the
            # orchestrator aborts cleanly.
            raise
        except MalformedLlmResponse as exc:
            last_error = exc
            continue

        return content

    # Primary model exhausted all attempts. Try fallback if configured.
    if config.fallback_model and not primary_used:
        primary_used = False  # Mark that we're using fallback
        logger.info(
            f"Primary model {config.llm_model!r} exhausted all attempts; "
            f"falling back to {config.fallback_model!r}"
        )

        for attempt_idx in range(config.max_attempts):
            # Build fallback-specific config with only the fields we need.
            fallback_config = ResolutionConfig(
                llm_model=config.fallback_model,
                llm_api_key=config.fallback_api_key,
                llm_api_base=config.fallback_api_base,
                llm_timeout=config.llm_timeout,
                tool_call_budget=config.tool_call_budget,
                max_attempts=config.max_attempts,
            )

            # Start each attempt from the base messages so retry state
            # doesn't leak across attempts.
            messages = [dict(m) for m in base_context.messages]
            if fix_up_prompt and attempt_idx > 0:
                messages.append(
                    {
                        "role": "user",
                        "content": (
                            f"Your previous resolution failed the build. "
                            f"Here is the fix-up instruction:\n\n{fix_up_prompt}"
                        ),
                    }
                )

            try:
                content, _final_calls = _run_single_attempt(
                    config=fallback_config,
                    conflicted_path=conflicted_path,
                    conflict_hunk=conflict_hunk,
                    commits_lookup=commits_lookup,
                    tool_runner=tool_runner,
                    messages=messages,
                    tool_calls_used=0,
                )
            except BudgetExhausted:
                raise
            except MalformedLlmResponse as exc:
                last_error = exc
                continue

            return content

    # All attempts exhausted (primary + fallback).
    raise LlmError(
        f"resolver exhausted all model attempts (primary + fallback) "
        f"for {conflicted_path}: {last_error}"
    )


__all__ = [
    "CommitsLookup",
    "ResolutionConfig",
    "run_resolution",
]
