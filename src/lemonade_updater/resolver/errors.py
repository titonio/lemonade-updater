"""Resolver-specific typed exceptions.

The resolver defines:

- :class:`BudgetExhausted` -- per-conflict tool-call budget exceeded.
  This is re-exported from :mod:`lemonade_updater.errors` so callers
  can import the resolver's full exception set from one place.
- :class:`LlmError` -- the resolution loop gave up after ``max_attempts``
  retries. Raised so the orchestrator can abort the rebase cleanly.
- :class:`ToolNotAllowed` -- the LLM (or a buggy caller) tried to
  invoke a tool name that is not in the closed registry.
"""

from __future__ import annotations

from lemonade_updater.errors import BudgetExhausted, LemonadeError


class LlmError(LemonadeError):
    """The LLM resolution loop gave up after exhausting its retry budget.

    Distinct from :class:`BudgetExhausted` (which is per-conflict
    tool-call budget). ``LlmError`` is raised when the orchestrator's
    fix-up prompt strategy did not produce a passing resolution within
    ``max_attempts`` attempts.
    """


class ToolNotAllowed(LemonadeError):
    """The LLM invoked a tool name that is not in the closed registry.

    Attributes:
        name: The offending tool name (as the LLM emitted it).
    """

    def __init__(self, name: str) -> None:
        super().__init__(f"tool {name!r} is not in the resolver's closed tool registry")
        self.name: str = name


__all__ = ["BudgetExhausted", "LlmError", "ToolNotAllowed"]
