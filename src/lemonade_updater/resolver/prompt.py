"""Assemble the base context for one conflict-resolution attempt.

The resolver does NOT touch the working copy -- it receives the
conflicted hunk text + commit metadata from the orchestrator and
assembles the message list it will send to the LLM.

Per ADR-0001, the message list advertises exactly the six read-only
tools from :mod:`lemonade_updater.resolver.tools`. There is no
``run_command``-style tool -- the registry is closed.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from lemonade_updater.resolver.tools import ToolDefinition, tool_registry

# ---------------------------------------------------------------------------
# Public models
# ---------------------------------------------------------------------------


class CommitInfo(BaseModel):
    """Metadata for one of the two commits that touched the conflicted file.

    Attributes:
        sha: Full commit SHA.
        message: Full commit message (subject + body, separated by blank line).
        author: Author name and email in ``"Name <email>"`` form.
        diff_stats: ``git diff --stat`` style stats, one or more lines.
    """

    model_config = ConfigDict(frozen=True)

    sha: str = Field(description="Full commit SHA.")
    message: str = Field(description="Full commit message (subject + body).")
    author: str = Field(description="Author name and email in 'Name <email>' form.")
    diff_stats: str = Field(description="git diff --stat output for this commit.")


class BaseContext(BaseModel):
    """The assembled base context for one conflict-resolution attempt.

    Attributes:
        conflicted_path: Absolute path to the file in conflict.
        conflict_hunk: The conflicted hunk(s) verbatim, including the
            ``<<<<<<<`` / ``=======`` / ``>>>>>>>`` markers.
        upstream: Metadata for the upstream commit that touched the file.
        fork: Metadata for the fork commit that touched the file.
        messages: A ready-to-send message list for the LLM. The system
            message declares the resolver's role; the user message
            embeds the conflict hunk and commit metadata.
    """

    model_config = ConfigDict(frozen=True)

    conflicted_path: Path = Field(description="Absolute path to the conflicted file.")
    conflict_hunk: str = Field(description="Verbatim conflicted hunk text.")
    upstream: CommitInfo = Field(description="Upstream commit metadata.")
    fork: CommitInfo = Field(description="Fork commit metadata.")
    messages: list[dict[str, Any]] = Field(
        description="Pre-assembled message list (system + user) ready to send to litellm."
    )


# ---------------------------------------------------------------------------
# Assembly
# ---------------------------------------------------------------------------

_SYSTEM_PROMPT = (
    "You are the lemonade-updater conflict resolver. The user will supply "
    "a file with rebase conflict markers and metadata about the upstream "
    "and fork commits that touched the file. Read enough of the working "
    "copy with the read-only tools to understand the conflict, then "
    "respond with the fully resolved file contents. "
    "Your response will be written verbatim to disk by the orchestrator. "
    "To produce your answer, you MUST follow this exact format:\n"
    "1. You may include any reasoning or commentary first (this is stripped automatically).\n"
    "2. Then write the line ===FILE_START=== on its own line.\n"
    "3. Then write the resolved file content until the end of your response.\n"
    "Do NOT wrap the file content in code fences. "
    "IMPORTANT: Only use the tools provided in the function list (read_file, "
    "list_dir, grep, git_log, git_diff, git_blame). Do NOT attempt to use "
    "bash, run_command, shell_exec, or any other tool; they are unavailable. "
    "Special guidance for two paths: "
    "(1) src/cpp/resources/backend_versions.json is a semantic JSON file; "
    "the llamacpp-rocmfp4.rocm field is checked at install time by "
    "install_from_github(), so a resolved conflict must still parse as "
    "valid JSON and preserve the structure of the file (do not invent or "
    "drop fields). "
    "(2) contrib/rocmfp4/ holds staged artifacts (the llama-rocmfp4-server "
    "binary, libggml/libllama/libmtmd shared libraries, and a version.txt) "
    "that the Dockerfile COPYs into the image; treat the directory as a "
    "deployment artifact and never wipe or rewrite the staged files in a "
    "conflict resolution."
)


def _format_commit_block(label: str, commit: CommitInfo) -> str:
    """Format one commit's metadata as a labeled markdown block."""
    return (
        f"### {label}\n"
        f"- sha: `{commit.sha}`\n"
        f"- author: {commit.author}\n"
        f"- diff stats:\n```\n{commit.diff_stats}\n```\n"
        f"- message:\n```\n{commit.message}\n```\n"
    )


def assemble_base_context(
    *,
    conflicted_path: Path,
    conflict_hunk: str,
    upstream: CommitInfo,
    fork: CommitInfo,
) -> tuple[BaseContext, list[ToolDefinition]]:
    """Assemble the base context + tool list for one conflict attempt.

    Args:
        conflicted_path: Absolute path to the file in conflict. The
            resolver does NOT read this file itself -- the orchestrator
            passes the relevant hunk text in ``conflict_hunk``.
        conflict_hunk: The conflicted hunk(s) verbatim, including the
            ``<<<<<<<`` / ``=======`` / ``>>>>>>>`` markers.
        upstream: Metadata for the upstream commit.
        fork: Metadata for the fork commit.

    Returns:
        A tuple ``(BaseContext, [ToolDefinition])``. The context's
        ``messages`` field is ready to send to ``litellm.completion``
        (minus the ``tools`` kwarg, which the caller supplies).
    """
    user_text = (
        f"Conflicted file: `{conflicted_path}`\n\n"
        "## Conflict hunk(s) verbatim\n"
        "```\n"
        f"{conflict_hunk}\n"
        "```\n\n"
        "## Commit metadata\n\n"
        f"{_format_commit_block('upstream', upstream)}\n"
        f"{_format_commit_block('fork', fork)}\n\n"
        "Use the read-only tools (read_file, list_dir, grep, git_log, "
        "git_diff, git_blame) to gather any extra context you need. "
        "Reply with the full resolved file contents only."
    )

    messages: list[dict[str, Any]] = [
        {"role": "system", "content": _SYSTEM_PROMPT},
        {"role": "user", "content": user_text},
    ]

    context = BaseContext(
        conflicted_path=conflicted_path,
        conflict_hunk=conflict_hunk,
        upstream=upstream,
        fork=fork,
        messages=messages,
    )

    return context, tool_registry()


__all__ = ["BaseContext", "CommitInfo", "assemble_base_context"]
