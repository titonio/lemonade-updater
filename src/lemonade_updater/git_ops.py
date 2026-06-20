"""Thin wrappers around git operations on the Fork.

Per CONTEXT.md, the Fork is the local working copy of lemonade-server.ai
that holds the user's custom changes. Slice 004 wires the first
operation: ``fetch_upstream`` runs ``git fetch <remote> <branch>`` and
returns the new remote-tracking SHA. Slice 008 will add the rebase
helpers.
"""

from __future__ import annotations

import subprocess
from pathlib import Path

from lemonade_updater.errors import GitError


def fetch_upstream(repo: Path, *, remote: str = "origin", branch: str = "main") -> str:
    """Fetch ``remote/branch`` into ``repo`` and return the new SHA.

    Args:
        repo: Filesystem path to the Fork (a git working copy).
        remote: Remote name to fetch from. Defaults to ``"origin"``.
        branch: Branch on the remote to fetch. Defaults to ``"main"``.

    Returns:
        The full SHA of ``<remote>/<branch>`` after the fetch.

    Raises:
        GitError: If ``git fetch`` or ``git rev-parse`` fails.
    """
    fetch_proc = subprocess.run(  # noqa: S603 -- controlled git call
        ["git", "fetch", remote, branch],
        cwd=repo,
        capture_output=True,
        text=True,
        check=False,
    )
    if fetch_proc.returncode != 0:
        raise GitError(
            f"git fetch {remote} {branch} failed in {repo}: "
            f"{fetch_proc.stderr.strip() or fetch_proc.stdout.strip()}"
        )

    rev_proc = subprocess.run(  # noqa: S603 -- controlled git call
        ["git", "rev-parse", f"{remote}/{branch}"],
        cwd=repo,
        capture_output=True,
        text=True,
        check=False,
    )
    if rev_proc.returncode != 0:
        raise GitError(
            f"git rev-parse {remote}/{branch} failed in {repo}: "
            f"{rev_proc.stderr.strip() or rev_proc.stdout.strip()}"
        )
    return rev_proc.stdout.strip()
