"""Regression net for ADR-0001: the resolver must not expose a shell.

The LLM conflict-resolver receives a fixed set of read-only tools
(``read_file``, ``list_dir``, ``grep``, ``git_log``, ``git_diff``,
``git_blame``). ADR-0001 forbids a generic execution tool such as
``run_command``, ``shell_exec``, ``bash``, or ``subprocess_run``. This
test pins both the registry size (exactly six) and the absence of any
shell-like name, so a future contributor adding a generic tool is
caught in CI rather than in production.
"""

from __future__ import annotations

import re

import pytest

# Names a shell-execution tool MUST NOT be registered under. Kept as a
# small, intentional set so legitimate tool additions (e.g. a new
# read-only git helper) are not over-flagged.
_FORBIDDEN_TOOL_NAMES = frozenset(
    {
        "run_command",
        "shell_exec",
        "bash",
        "sh",
        "subprocess_run",
        "exec",
        "execute",
        "system",
        "popen",
        "shell",
    }
)


def _expected_tool_names() -> set[str]:
    """The six read-only tools from ADR-0001."""
    return {"read_file", "list_dir", "grep", "git_log", "git_diff", "git_blame"}


def test_tool_registry_contains_exactly_six_tools() -> None:
    """The resolver's tool registry must contain exactly six tools."""
    from lemonade_updater.resolver.tools import tool_registry

    names = {tool.name for tool in tool_registry()}
    assert names == _expected_tool_names(), (
        f"Expected exactly the six ADR-0001 tools, got {sorted(names)}"
    )
    assert len(names) == 6


@pytest.mark.parametrize("forbidden", sorted(_FORBIDDEN_TOOL_NAMES))
def test_tool_registry_does_not_contain_shell_tool(forbidden: str) -> None:
    """No generic shell-execution tool may be in the registry."""
    from lemonade_updater.resolver.tools import tool_registry

    names = {tool.name for tool in tool_registry()}
    assert forbidden not in names, f"ADR-0001 forbids tool {forbidden!r} but it is in the registry"


def test_tool_registry_names_are_case_sensitive_and_lowercase() -> None:
    """Tool names follow litellm/OpenAI convention: lowercase snake_case.

    This guards against accidental additions of variants like
    ``Run_Command`` that a regex check might miss.
    """
    from lemonade_updater.resolver.tools import tool_registry

    pattern = re.compile(r"^[a-z][a-z0-9_]*$")
    for tool in tool_registry():
        assert pattern.match(tool.name), (
            f"Tool name {tool.name!r} does not match lowercase snake_case"
        )
