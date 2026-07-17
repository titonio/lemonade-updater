"""Tests for litellm response parsing (resolver/client.py).

The resolver's internal state is a Pydantic model with these fields:

- ``content``: the LLM's textual reply (None when it was a pure tool call).
- ``tool_calls``: a list of ``ParsedToolCall`` records, each with
  ``id``, ``name``, ``arguments`` (dict, not raw JSON string).

Parsing must NOT silently drop fields. If the LLM response is
malformed (no ``choices`` field, missing ``message`` key, unparseable
arguments JSON), the parser raises an exception -- the orchestrator
will then convert that to an LlmError.
"""

from __future__ import annotations

from typing import Any

import pytest


def _litellm_response(
    content: str | None,
    tool_calls: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Build a fake litellm ModelResponse shape (just the dict)."""
    msg: dict[str, Any] = {"role": "assistant"}
    if content is not None:
        msg["content"] = content
    if tool_calls is not None:
        msg["tool_calls"] = tool_calls
    return {
        "id": "chatcmpl-abc",
        "choices": [
            {
                "index": 0,
                "message": msg,
                "finish_reason": "stop" if tool_calls is None else "tool_calls",
            }
        ],
    }


def test_parse_response_extracts_text_content() -> None:
    """A pure-text response is parsed with content set and tool_calls empty."""
    from lemonade_updater.resolver.client import parse_response

    state = parse_response(_litellm_response("resolved file contents here"))
    assert state.content == "resolved file contents here"
    assert state.tool_calls == []


def test_parse_response_extracts_single_tool_call() -> None:
    """A single tool call is parsed with id/name/arguments (no silent drops)."""
    from lemonade_updater.resolver.client import parse_response

    response = _litellm_response(
        None,
        tool_calls=[
            {
                "id": "call_001",
                "type": "function",
                "function": {
                    "name": "read_file",
                    "arguments": '{"path": "/tmp/Dockerfile"}',
                },
            }
        ],
    )
    state = parse_response(response)
    assert state.content is None
    assert len(state.tool_calls) == 1
    call = state.tool_calls[0]
    assert call.id == "call_001"
    assert call.name == "read_file"
    # arguments is a dict (decoded from JSON), not a raw string.
    assert call.arguments == {"path": "/tmp/Dockerfile"}


def test_parse_response_extracts_multiple_tool_calls() -> None:
    """Multiple tool calls are preserved in order, all fields parsed."""
    from lemonade_updater.resolver.client import parse_response

    response = _litellm_response(
        None,
        tool_calls=[
            {
                "id": "call_001",
                "type": "function",
                "function": {
                    "name": "read_file",
                    "arguments": '{"path": "/tmp/Dockerfile"}',
                },
            },
            {
                "id": "call_002",
                "type": "function",
                "function": {
                    "name": "grep",
                    "arguments": '{"pattern": "FROM", "path": "/tmp"}',
                },
            },
        ],
    )
    state = parse_response(response)
    assert len(state.tool_calls) == 2
    assert state.tool_calls[0].name == "read_file"
    assert state.tool_calls[0].arguments == {"path": "/tmp/Dockerfile"}
    assert state.tool_calls[1].name == "grep"
    assert state.tool_calls[1].arguments == {"pattern": "FROM", "path": "/tmp"}


def test_parse_response_raises_on_missing_choices() -> None:
    """A response with no 'choices' field raises an error."""
    from lemonade_updater.resolver.client import MalformedLlmResponse, parse_response

    with pytest.raises(MalformedLlmResponse, match="choices"):
        parse_response({"id": "chatcmpl-abc"})


def test_parse_response_raises_on_missing_message() -> None:
    """A choice without a 'message' field raises an error."""
    from lemonade_updater.resolver.client import MalformedLlmResponse, parse_response

    with pytest.raises(MalformedLlmResponse, match="message"):
        parse_response({"choices": [{"index": 0, "finish_reason": "stop"}]})


def test_parse_response_raises_on_malformed_arguments_json() -> None:
    """A tool call whose 'arguments' is not valid JSON raises an error."""
    from lemonade_updater.resolver.client import MalformedLlmResponse, parse_response

    response = _litellm_response(
        None,
        tool_calls=[
            {
                "id": "call_001",
                "type": "function",
                "function": {
                    "name": "read_file",
                    "arguments": "not json {",
                },
            }
        ],
    )
    with pytest.raises(MalformedLlmResponse):
        parse_response(response)


# ---------------------------------------------------------------------------
# dispatch_tool_call: recoverable error handling
# ---------------------------------------------------------------------------


class _RaisingRunner:
    """Minimal ToolRunner stub whose ``read_file`` always raises OSError.

    Used to verify the dispatcher's belt-and-braces OSError guard: a
    runner that raises (e.g. ``IsADirectoryError`` from an unanticipated
    path type) must surface as a tool-result error string, NOT escape
    out of ``dispatch_tool_call`` and crash the resolution attempt.
    """

    def read_file(self, args: Any) -> str:
        raise IsADirectoryError(21, "Is a directory", args.path)

    def list_dir(self, args: Any) -> list[str]:
        raise NotImplementedError

    def grep(self, args: Any) -> list[Any]:
        raise NotImplementedError

    def git_log(self, args: Any) -> list[Any]:
        raise NotImplementedError

    def git_diff(self, args: Any) -> str:
        raise NotImplementedError

    def git_blame(self, args: Any) -> list[Any]:
        raise NotImplementedError


def test_dispatch_tool_call_converts_oserror_to_error_string() -> None:
    """An OSError from a runner method becomes a tool-result error string.

    Regression for the IsADirectoryError crash: previously, a runner
    raising OSError escaped past ``dispatch_tool_call`` and out of
    ``_resolve_conflicts``, leaving the rebase mid-flight with no
    rollback. Now it surfaces as ``{"name": ..., "result": "error: ..."}``
    so the LLM can react on its next turn.
    """
    from lemonade_updater.resolver.client import ParsedToolCall, dispatch_tool_call

    call = ParsedToolCall(
        id="call_err",
        name="read_file",
        arguments={"path": "/some/directory"},
    )
    result = dispatch_tool_call(call, _RaisingRunner())  # type: ignore[arg-type]

    assert result["name"] == "read_file"
    assert isinstance(result["result"], str)
    assert result["result"].startswith("error:")
    assert "Is a directory" in result["result"]


def test_dispatch_tool_call_propagates_tool_not_allowed() -> None:
    """A disallowed tool name still raises ToolNotAllowed (no regression).

    The OSError guard must not swallow :class:`ToolNotAllowed`, which is
    the dispatcher's signal that the closed registry was bypassed and
    the orchestrator should abort the rebase.
    """
    from lemonade_updater.resolver.client import ParsedToolCall, ToolNotAllowed, dispatch_tool_call

    call = ParsedToolCall(
        id="call_bad",
        name="run_command",
        arguments={"cmd": "rm -rf /"},
    )
    with pytest.raises(ToolNotAllowed):
        dispatch_tool_call(call, _RaisingRunner())  # type: ignore[arg-type]
