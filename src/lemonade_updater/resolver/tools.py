"""Read-only tools exposed to the LLM during conflict resolution.

Per ADR-0001, the resolver must never receive a generic shell-execution
tool (``run_command``, ``shell_exec``, ``bash``, ``subprocess_run``,
...). Its only tools are the six inspection tools defined here:

- :class:`ReadFile`  -- read a single file
- :class:`ListDir`   -- list a directory
- :class:`Grep`      -- search files for a pattern
- :class:`GitLog`    -- recent commits touching a path
- :class:`GitDiff`   -- diff between two refs
- :class:`GitBlame`  -- per-line authorship of a path

Each tool is a Pydantic v2 ``BaseModel`` with explicit field
descriptions so litellm can convert it to a JSON schema for the LLM.

The closed registry is enforced by
``tests/resolver/test_shell_exclusion.py``. Adding a tool requires
editing this file (and re-running that test); there is no dynamic
registration surface.
"""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel, ConfigDict, Field

# ---------------------------------------------------------------------------
# Result / payload models
# ---------------------------------------------------------------------------


class Match(BaseModel):
    """A single grep hit (one match line, with surrounding context)."""

    model_config = ConfigDict(frozen=True)

    path: str = Field(description="File path containing the match (relative to the repo root).")
    line_number: int = Field(description="1-indexed line number of the match.")
    line: str = Field(description="The matched line text, with the trailing newline stripped.")


class Commit(BaseModel):
    """One commit returned by :class:`GitLog`."""

    model_config = ConfigDict(frozen=True)

    sha: str = Field(description="Full commit SHA.")
    author: str = Field(description="Author name and email in 'Name <email>' form.")
    date: str = Field(description="ISO-8601 commit date.")
    subject: str = Field(description="First line of the commit message.")


class BlameLine(BaseModel):
    """One line of blame output for a range of lines."""

    model_config = ConfigDict(frozen=True)

    line_number: int = Field(description="1-indexed line number in the file.")
    sha: str = Field(description="Commit SHA that last touched this line.")
    author: str = Field(description="Author of that commit.")
    line: str = Field(description="The line text, with the trailing newline stripped.")


# ---------------------------------------------------------------------------
# Tool Pydantic models
# ---------------------------------------------------------------------------
#
# These are the six Pydantic models that double as litellm "function"
# tool definitions. litellm looks at the model's ``model_json_schema()``
# (which honours ``Field(description=...)``) and wraps them in the
# OpenAI-style ``{"type": "function", "function": {...}}`` envelope.


class ReadFile(BaseModel):
    """Read the entire contents of a single file."""

    path: str = Field(description="Absolute path to the file to read.")


class ListDir(BaseModel):
    """List entries in a directory (non-recursive)."""

    path: str = Field(description="Absolute path to the directory to list.")


class Grep(BaseModel):
    """Search for a regex pattern across files in a directory tree."""

    pattern: str = Field(description="Python regular expression to search for.")
    path: str = Field(description="Absolute path to the directory to search in.")
    glob: str | None = Field(
        default=None,
        description="Optional glob filter (e.g. '*.py'); applied after the regex search.",
    )


class GitLog(BaseModel):
    """List recent commits touching a path."""

    path: str = Field(description="Absolute path to the file to inspect.")
    max_commits: int = Field(
        default=10,
        description="Maximum number of commits to return. Defaults to 10.",
    )


class GitDiff(BaseModel):
    """Show the unified diff between two refs."""

    ref_a: str = Field(description="The 'before' ref (commit SHA, branch, or tag).")
    ref_b: str = Field(description="The 'after' ref (commit SHA, branch, or tag).")
    path: str | None = Field(
        default=None,
        description="Optional path to scope the diff to. Defaults to whole tree.",
    )


class GitBlame(BaseModel):
    """Show line-by-line authorship for a range of lines."""

    path: str = Field(description="Absolute path to the file to blame.")
    start_line: int = Field(description="1-indexed first line of the range (inclusive).")
    end_line: int = Field(description="1-indexed last line of the range (inclusive).")


# ---------------------------------------------------------------------------
# Closed tool registry
# ---------------------------------------------------------------------------
#
# Adding a tool here is the ONLY way to extend the LLM's toolset. The
# closed set is enforced by tests/resolver/test_shell_exclusion.py.


class ToolDefinition(BaseModel):
    """A single tool's name + JSON schema, ready for litellm.

    The schema is computed once from the Pydantic model and stored so
    tests can assert against it without re-running Pydantic's
    machinery on every call.
    """

    model_config = ConfigDict(frozen=True)

    name: str = Field(description="The tool's invocation name (lowercase snake_case).")
    description: str = Field(description="Human-readable description of what the tool does.")
    parameters: dict[str, Any] = Field(
        description="JSON schema for the tool's arguments (litellm/OpenAI function-calling format)."
    )


_TOOL_MODELS: tuple[type[BaseModel], ...] = (
    ReadFile,
    ListDir,
    Grep,
    GitLog,
    GitDiff,
    GitBlame,
)


def tool_registry() -> list[ToolDefinition]:
    """Return the closed list of tool definitions exposed to the LLM.

    The order of the returned list is stable across calls: it follows
    ``_TOOL_MODELS`` (read_file, list_dir, grep, git_log, git_diff,
    git_blame). Adding a tool means appending a new ``BaseModel``
    subclass to ``_TOOL_MODELS`` AND updating
    ``tests/resolver/test_shell_exclusion.py`` to keep its
    ``_expected_tool_names()`` set in sync.

    Returns:
        A list of :class:`ToolDefinition` objects, one per tool.
    """
    registry: list[ToolDefinition] = []
    for model in _TOOL_MODELS:
        # ``model_json_schema()`` returns the JSON Schema for the
        # model's fields, which is what litellm needs under the
        # ``function.parameters`` key.
        schema = model.model_json_schema()
        # The schema's top-level ``title`` is the class name. Use the
        # class's ``__tool_name__`` attribute if present (snake_case
        # form); otherwise derive it.
        name = getattr(model, "__tool_name__", None)
        if not isinstance(name, str):
            # Fallback: lowercased class name with snake_case
            # conversion. The explicit ``__tool_name__`` attribute
            # below keeps the registry stable and grep-able.
            camel = model.__name__
            snake = _camel_to_snake(camel)
            name = snake
        description = (model.__doc__ or "").strip()
        registry.append(
            ToolDefinition(
                name=name,
                description=description,
                parameters=schema,
            )
        )
    return registry


def _camel_to_snake(name: str) -> str:
    """Convert a CamelCase class name to snake_case (best-effort).

    The tool models below declare ``__tool_name__`` explicitly, so this
    helper is only used as a safety net.
    """
    out: list[str] = []
    for idx, ch in enumerate(name):
        if ch.isupper() and idx > 0 and not name[idx - 1].isupper():
            out.append("_")
        out.append(ch.lower())
    return "".join(out)


# Explicit tool names (snake_case). These attributes are the source of
# truth -- the registry reads them via ``__tool_name__`` rather than
# guessing from the class name.
ReadFile.__tool_name__ = "read_file"  # type: ignore[attr-defined]
ListDir.__tool_name__ = "list_dir"  # type: ignore[attr-defined]
Grep.__tool_name__ = "grep"  # type: ignore[attr-defined]
GitLog.__tool_name__ = "git_log"  # type: ignore[attr-defined]
GitDiff.__tool_name__ = "git_diff"  # type: ignore[attr-defined]
GitBlame.__tool_name__ = "git_blame"  # type: ignore[attr-defined]


__all__ = [
    "BlameLine",
    "Commit",
    "GitBlame",
    "GitDiff",
    "GitLog",
    "Grep",
    "ListDir",
    "Match",
    "ReadFile",
    "ToolDefinition",
    "tool_registry",
]
