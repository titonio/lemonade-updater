"""Tests for resolver-specific exceptions.

The resolver defines three typed exceptions that downstream callers
(orchestrator, tests) match on:

- ``BudgetExhausted`` -- per-conflict tool-call budget exceeded
- ``LlmError``        -- the LLM resolution loop gave up after max attempts
- ``ToolNotAllowed(name)`` -- a tool name was rejected by the registry

``BudgetExhausted`` already lives in ``lemonade_updater.errors`` from
slice 002. The resolver's version re-exports it under its own
namespace for convenience, so this test pins both the re-export and
the two resolver-only exceptions.
"""

from __future__ import annotations

import pytest

from lemonade_updater.errors import BudgetExhausted as RootBudgetExhausted


def test_budget_exhausted_is_re_exported_from_resolver_errors() -> None:
    """resolver.errors.BudgetExhausted is the same class as the root one."""
    from lemonade_updater.resolver.errors import BudgetExhausted

    assert BudgetExhausted is RootBudgetExhausted


def test_llm_error_is_typed_exception() -> None:
    """LlmError is a distinct Exception subclass."""
    from lemonade_updater.resolver.errors import LlmError

    assert issubclass(LlmError, Exception)
    with pytest.raises(LlmError, match="bad"):
        raise LlmError("bad response")


def test_tool_not_allowed_carries_name() -> None:
    """ToolNotAllowed carries the offending tool name as an attribute."""
    from lemonade_updater.resolver.errors import ToolNotAllowed

    exc = ToolNotAllowed("run_command")
    assert exc.name == "run_command"
    assert "run_command" in str(exc)
    with pytest.raises(ToolNotAllowed):
        raise ToolNotAllowed("bash")
