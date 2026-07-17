"""Litellm wrapper for the LLM conflict resolver.

This module owns the integration with ``litellm.completion`` for the
resolver subpackage. Per ADR-0001, the LLM is given ONLY the six
read-only inspection tools declared in
:mod:`lemonade_updater.resolver.tools`. There is no ``run_command``,
``shell_exec``, or any other generic-execution tool -- adding one
requires overriding ADR-0001 explicitly via a new ADR.

Public surface:

- :class:`ParsedToolCall` -- one tool call with ``id``, ``name``,
  ``arguments`` (decoded to a dict, never a raw JSON string).
- :class:`AssistantState` -- the resolver's view of one LLM response:
  ``content`` (text reply, or None if it was a pure tool call) plus
  a list of ``ParsedToolCall`` records.
- :func:`parse_response` -- turn a litellm ModelResponse into an
  ``AssistantState``. Raises on malformed responses.
- :func:`dispatch_tool_call` -- execute one tool call against the
  working copy passed in. The dispatcher rejects tool names that
  are not in the closed registry with :class:`ToolNotAllowed`.

The :func:`run_resolution` orchestration loop lives in
:mod:`lemonade_updater.resolver.run`, not here. This module is the
"litellm I/O and dispatch" surface only.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Protocol

from pydantic import BaseModel, ConfigDict, Field

from lemonade_updater.resolver.errors import ToolNotAllowed
from lemonade_updater.resolver.tools import (
    BlameLine,
    Commit,
    GitBlame,
    GitDiff,
    GitLog,
    Grep,
    ListDir,
    Match,
    ReadFile,
    tool_registry,
)

# ---------------------------------------------------------------------------
# Response parsing models
# ---------------------------------------------------------------------------


class ParsedToolCall(BaseModel):
    """One tool call from the LLM, parsed into structured fields.

    ``arguments`` is the JSON-decoded dict, NOT the raw JSON string --
    callers never need to re-parse.
    """

    model_config = ConfigDict(frozen=True)

    id: str = Field(description="Tool-call id assigned by litellm/the LLM.")
    name: str = Field(description="Tool name as registered in the closed registry.")
    arguments: dict[str, Any] = Field(description="JSON-decoded arguments dict.")


class AssistantState(BaseModel):
    """The resolver's view of one LLM response.

    Attributes:
        content: Text content of the assistant message. ``None`` when
            the response was a pure tool call (no text).
        tool_calls: Ordered list of tool calls emitted in this response.
            Empty when the assistant replied with text only.
    """

    model_config = ConfigDict(frozen=True)

    content: str | None = Field(
        default=None,
        description="Plain-text content of the assistant message, if any.",
    )
    tool_calls: list[ParsedToolCall] = Field(  # type: ignore[reportUnknownVariableType]
        default_factory=list,
        description="Tool calls emitted by the assistant in this response.",
    )


# ---------------------------------------------------------------------------
# Parsing
# ---------------------------------------------------------------------------


class MalformedLlmResponse(ValueError):
    """Raised by :func:`parse_response` when a litellm response is unusable.

    Distinct from generic ``ValueError`` so callers (e.g. the
    orchestrator) can tell "the LLM answered nonsense" from
    "the user passed a bad argument".
    """


def _get_attr(obj: Any, key: str) -> Any:
    """Read ``key`` from ``obj`` whether it is a dict or an attribute bag.

    Returns ``Any`` because the input is the litellm ModelResponse
    surface, which is only partly typed. The calls below treat the
    return value defensively (typeof checks, JSON decoding).
    """
    if isinstance(obj, dict):
        return obj.get(key)  # type: ignore[reportUnknownMemberType]
    return getattr(obj, key, None)  # type: ignore[reportUnknownArgumentType,reportUnknownMemberType] # noqa: E501


def parse_response(response: Any) -> AssistantState:
    """Convert a litellm ``ModelResponse`` (or dict-shaped equivalent) into an ``AssistantState``.

    Args:
        response: A ``litellm.ModelResponse`` instance or a plain dict
            with the same shape (tests use the dict form).

    Returns:
        A validated :class:`AssistantState`.

    Raises:
        MalformedLlmResponse: When ``choices`` is missing, the first
            choice has no ``message`` key, or a tool call's
            ``arguments`` field is not valid JSON.
    """
    # The litellm ModelResponse attribute surface is dynamic and only
    # partly typed; every read goes through ``_get_attr`` (which itself
    # is typed ``Any``). All the intermediate values are ``Any`` here
    # by design -- pyright flags them as "partially unknown" because
    # of this; that's the correct trade-off (we type-check the
    # internal Pydantic models, not the external API surface).
    choices: Any = _get_attr(response, "choices")
    if not choices:
        raise MalformedLlmResponse("litellm response is missing 'choices'")

    first: Any = choices[0]
    message: Any = _get_attr(first, "message")
    if message is None:
        raise MalformedLlmResponse("litellm response choice is missing 'message'")

    content: Any = _get_attr(message, "content")
    if content is not None and not isinstance(content, str):
        # Some litellm shims return None for content when tool_calls is
        # the only thing; anything else is unexpected.
        raise MalformedLlmResponse(
            f"litellm response message 'content' must be str or None, got {type(content).__name__}"
        )

    raw_tool_calls: Any = _get_attr(message, "tool_calls") or []
    parsed: list[ParsedToolCall] = []
    for raw in raw_tool_calls:
        parsed.append(_parse_one_tool_call(raw))

    return AssistantState(content=content, tool_calls=parsed)


def _parse_one_tool_call(raw: Any) -> ParsedToolCall:
    """Parse one tool-call record out of a litellm response message."""
    call_id: Any = _get_attr(raw, "id")
    function: Any = _get_attr(raw, "function")
    name: Any = _get_attr(function, "name") if function is not None else _get_attr(raw, "name")
    raw_args: Any = (
        _get_attr(function, "arguments") if function is not None else _get_attr(raw, "arguments")
    )

    if not isinstance(call_id, str) or not call_id:
        raise MalformedLlmResponse("tool call is missing 'id'")
    if not isinstance(name, str) or not name:
        raise MalformedLlmResponse(f"tool call {call_id!r} is missing 'function.name'")

    # ``arguments`` may be a JSON string (OpenAI shape) or already a dict.
    arguments: dict[str, Any] = {}
    if isinstance(raw_args, dict):
        arguments = raw_args  # type: ignore[assignment]
    elif isinstance(raw_args, str):
        try:
            decoded: Any = json.loads(raw_args)
        except json.JSONDecodeError as exc:
            raise MalformedLlmResponse(
                f"tool call {call_id!r} ({name!r}) has malformed arguments JSON: {exc}"
            ) from exc
        if not isinstance(decoded, dict):
            raise MalformedLlmResponse(
                f"tool call {call_id!r} ({name!r}) arguments must decode to a JSON object, "
                f"got {type(decoded).__name__}"
            )
        arguments = decoded  # type: ignore[assignment]
    elif raw_args is None:
        # No arguments supplied -- treat as empty.
        arguments = {}
    else:
        raise MalformedLlmResponse(
            f"tool call {call_id!r} ({name!r}) has unsupported arguments type "
            f"{type(raw_args).__name__}"
        )

    return ParsedToolCall(id=call_id, name=name, arguments=arguments)


# ---------------------------------------------------------------------------
# Tool dispatch
# ---------------------------------------------------------------------------


class ToolRunner(Protocol):
    """Protocol for the per-tool dispatch callbacks the orchestrator supplies.

    The resolver never executes tools itself; it receives a ``ToolRunner``
    (or compatible mapping) from the orchestrator. The runner owns
    filesystem access to the working copy.
    """

    def read_file(self, args: ReadFile) -> str: ...
    def list_dir(self, args: ListDir) -> list[str]: ...
    def grep(self, args: Grep) -> list[Match]: ...
    def git_log(self, args: GitLog) -> list[Commit]: ...
    def git_diff(self, args: GitDiff) -> str: ...
    def git_blame(self, args: GitBlame) -> list[BlameLine]: ...


# Name -> (Pydantic model class). Kept module-local so it can't be
# mutated by importing modules.
_TOOL_MODEL_BY_NAME: dict[str, type[BaseModel]] = {
    "read_file": ReadFile,
    "list_dir": ListDir,
    "grep": Grep,
    "git_log": GitLog,
    "git_diff": GitDiff,
    "git_blame": GitBlame,
}


def _assert_tool_name_allowed(name: str) -> type[BaseModel]:
    """Return the Pydantic model class for ``name`` or raise ToolNotAllowed."""
    if name not in _TOOL_MODEL_BY_NAME:
        raise ToolNotAllowed(name)
    return _TOOL_MODEL_BY_NAME[name]


def tool_models_by_name() -> dict[str, type[BaseModel]]:
    """Return a copy of the registry's ``name -> model`` map.

    Read-only accessor for tests and the orchestrator. Adding a tool
    requires editing :mod:`lemonade_updater.resolver.tools` -- this map
    is derived, not authoritative.
    """
    return dict(_TOOL_MODEL_BY_NAME)


# ---------------------------------------------------------------------------
# Dispatch (with explicit name lookup, never by attribute on the runner)
# ---------------------------------------------------------------------------


def dispatch_tool_call(
    call: ParsedToolCall,
    runner: ToolRunner,
) -> dict[str, Any]:
    """Dispatch one parsed tool call against ``runner``.

    The dispatcher explicitly maps the tool ``name`` to a Pydantic
    arg-model and a runner method -- it NEVER calls ``getattr`` on the
    runner with the LLM-supplied name. This is the second line of
    defence after :func:`tool_registry`: even if a future bug lets a
    shell-like name through the registry, this dispatcher can only
    invoke the six pre-declared methods.

    Args:
        call: One parsed tool call from the LLM.
        runner: An object with the six ``read_file``/``list_dir``/etc.
            methods. The runner is responsible for any filesystem
            access; the resolver itself never touches the working copy.

    Returns:
        A JSON-serializable result dict suitable for inclusion in the
        next LLM message as a ``tool`` role entry.

    Raises:
        ToolNotAllowed: If ``call.name`` is not in the closed registry.
    """
    model_cls = _assert_tool_name_allowed(call.name)
    validated_args = model_cls.model_validate(call.arguments)

    # Belt-and-braces: a runner method that raises OSError (e.g. an
    # unanticipated path type, a permission error, a broken symlink)
    # must NOT crash the resolution attempt. Convert the error into a
    # tool-result string so the LLM can react on its next turn and
    # either retry with a corrected path or hand back pure-text
    # resolution. Runners should also return error strings for known
    # bad inputs (e.g. ``read_file`` on a directory); this guard is
    # the safety net for inputs no runner anticipates.
    try:
        if call.name == "read_file":
            result: Any = runner.read_file(validated_args)  # type: ignore[arg-type]
        elif call.name == "list_dir":
            result = runner.list_dir(validated_args)  # type: ignore[arg-type]
        elif call.name == "grep":
            result = runner.grep(validated_args)  # type: ignore[arg-type]
        elif call.name == "git_log":
            result = runner.git_log(validated_args)  # type: ignore[arg-type]
        elif call.name == "git_diff":
            result = runner.git_diff(validated_args)  # type: ignore[arg-type]
        elif call.name == "git_blame":
            result = runner.git_blame(validated_args)  # type: ignore[arg-type]
        else:  # pragma: no cover -- unreachable thanks to _assert_tool_name_allowed
            raise ToolNotAllowed(call.name)
    except OSError as exc:
        return {"name": call.name, "result": f"error: {exc}"}

    # Pydantic models serialize cleanly; plain strings/dicts already do.
    if hasattr(result, "model_dump"):
        return {"name": call.name, "result": result.model_dump()}  # type: ignore[reportUnknownMemberType]
    if isinstance(result, list) and result and hasattr(result[0], "model_dump"):  # type: ignore[reportUnknownArgumentType]
        return {  # type: ignore[reportUnknownArgumentType]
            "name": call.name,
            "result": [item.model_dump() for item in result],  # type: ignore[reportUnknownMemberType]
        }
    return {"name": call.name, "result": result}


# Silence the type checker on the Path import (kept available for
# future dispatch helpers that need to construct absolute paths).
_ = Path


__all__ = [
    "AssistantState",
    "MalformedLlmResponse",
    "ParsedToolCall",
    "ToolRunner",
    "dispatch_tool_call",
    "parse_response",
    "tool_models_by_name",
    # Re-exported for callers that want them via the client surface.
    "ReadFile",
    "ListDir",
    "Grep",
    "GitLog",
    "GitDiff",
    "GitBlame",
    "Commit",
    "Match",
    "BlameLine",
    "tool_registry",
]  # type: ignore[list-item] # noqa: RUF022
