"""Thin wrappers around git operations on the Fork.

Per CONTEXT.md, the Fork is the local working copy of lemonade-server.ai
that holds the user's custom changes.

Slice 004 wires the first operation: ``fetch_upstream`` runs
``git fetch <remote> <branch>`` and returns the new remote-tracking SHA.

Slice 005 adds the image-tag primitives the rollback path uses:
``tag_image``, ``list_retained_images``, ``prune_images``,
``previous_image_sha``. These wrap the docker CLI (not git), but live
here so the backup + rollback machinery has a single import surface
beyond ``backup.py`` proper.

Slice 006 adds the rebase orchestration primitives:
``current_head``, ``start_rebase`` (with outcome detection),
``abort_rebase`` (idempotent), ``conflicted_files``.
"""

from __future__ import annotations

import enum
import subprocess
from pathlib import Path

from lemonade_updater.errors import GitError, RollbackFailed


def _run_git(repo: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(  # noqa: S603 -- controlled git call
        ["git", *args],
        cwd=repo,
        capture_output=True,
        text=True,
        check=False,
    )


def _run_docker(*args: str) -> subprocess.CompletedProcess[str]:
    """Run a docker CLI command and return the completed process."""
    return subprocess.run(  # noqa: S603 -- controlled docker call
        ["docker", *args],
        capture_output=True,
        text=True,
        check=False,
    )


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
    fetch_proc = _run_git(repo, "fetch", remote, branch)
    if fetch_proc.returncode != 0:
        raise GitError(
            f"git fetch {remote} {branch} failed in {repo}: "
            f"{fetch_proc.stderr.strip() or fetch_proc.stdout.strip()}"
        )

    rev_proc = _run_git(repo, "rev-parse", f"{remote}/{branch}")
    if rev_proc.returncode != 0:
        raise GitError(
            f"git rev-parse {remote}/{branch} failed in {repo}: "
            f"{rev_proc.stderr.strip() or rev_proc.stdout.strip()}"
        )
    return rev_proc.stdout.strip()


# -- Image-tag primitives ---------------------------------------------------
#
# These wrap the docker CLI (not git) but are exposed here per the
# slice-005 spec's acceptance criteria. They are not yet wired into
# the `run` workflow -- that is slice 008.


def tag_image(sha: str) -> None:
    """Tag ``lemonade:<sha>`` as ``lemonade:current`` (the mutable tag).

    After a successful build, the freshly built image (already tagged
    ``lemonade:<sha>``) is re-tagged to ``lemonade:current`` so the
    docker-compose file always references a stable name.

    Args:
        sha: The git SHA that the image was built from; forms the
            versioned tag ``lemonade:<sha>``.

    Raises:
        RollbackFailed: If the underlying ``docker tag`` call fails.
            (Using ``RollbackFailed`` as the umbrella exception for
            backup/rollback operations; the slice-005 spec lumps
            image-tag failures under the rollback error family.)
    """
    proc = _run_docker("tag", f"lemonade:{sha}", "lemonade:current")
    if proc.returncode != 0:
        raise RollbackFailed(
            f"docker tag lemonade:{sha} lemonade:current failed: "
            f"{proc.stderr.strip() or proc.stdout.strip()}"
        )


def list_retained_images() -> list[str]:
    """List the versioned ``lemonade:<sha>`` images currently in Docker.

    Returns:
        A list of strings like ``["lemonade:abc1234", "lemonade:def5678"]``,
        as returned by ``docker images --format "{{.Repository}}:{{.Tag}}"
        lemonade:*``. Order is whatever Docker returns.

    Raises:
        RollbackFailed: If the underlying ``docker images`` call fails.
    """
    proc = _run_docker(
        "images",
        "--format",
        "{{.Repository}}:{{.Tag}}",
        "lemonade:*",
    )
    if proc.returncode != 0:
        raise RollbackFailed(
            f"docker images lemonade:* failed: " f"{proc.stderr.strip() or proc.stdout.strip()}"
        )
    return [line for line in proc.stdout.splitlines() if line.strip()]


def _image_created_at(tag: str) -> str:
    """Return the Created timestamp for ``tag`` via ``docker inspect``."""
    proc = _run_docker("inspect", "--format", "{{.Created}}", tag)
    if proc.returncode != 0:
        raise RollbackFailed(
            f"docker inspect {tag} failed: " f"{proc.stderr.strip() or proc.stdout.strip()}"
        )
    return proc.stdout.strip()


def _sort_by_created_desc(tags: list[str]) -> list[str]:
    """Sort ``tags`` (each ``lemonade:<sha>``) by image Created, newest first."""

    def created(tag: str) -> str:
        return _image_created_at(tag)

    return sorted(tags, key=created, reverse=True)


def prune_images(keep_last_n: int = 5) -> None:
    """Remove all but the ``keep_last_n`` most recent ``lemonade:<sha>`` images.

    "Most recent" is determined by each image's ``Created`` timestamp
    (via ``docker inspect``), not by tag lex order -- SHAs do not sort
    chronologically.

    Args:
        keep_last_n: Number of images to retain. Defaults to 5 per
            CONTEXT.md.

    Raises:
        RollbackFailed: If any underlying ``docker`` call fails.
    """
    retained = list_retained_images()
    if len(retained) <= keep_last_n:
        return
    sorted_retained = _sort_by_created_desc(retained)
    to_remove = sorted_retained[keep_last_n:]
    for tag in to_remove:
        proc = _run_docker("rmi", tag)
        if proc.returncode != 0:
            raise RollbackFailed(
                f"docker rmi {tag} failed: " f"{proc.stderr.strip() or proc.stdout.strip()}"
            )


def previous_image_sha() -> str | None:
    """Return the SHA of the most recent ``lemonade:<sha>`` image.

    Returns the most recent by image ``Created`` timestamp, NOT by tag
    lex order (SHAs are not chronological). Used by the rollback path
    to decide which versioned tag to retag to ``lemonade:current``.

    Returns:
        The SHA portion (after ``lemonade:``) of the most recent
        retained image, or ``None`` if no images are retained.

    Raises:
        RollbackFailed: If any underlying ``docker`` call fails.
    """
    retained = list_retained_images()
    if not retained:
        return None
    sorted_retained = _sort_by_created_desc(retained)
    newest = sorted_retained[0]
    if ":" in newest:
        return newest.split(":", 1)[1]
    return newest


# -- Rebase orchestration (slice 006) ------------------------------------------
#
# ``start_rebase`` runs ``git rebase`` against the supplied upstream SHA
# and reports back which of the four canonical outcomes occurred:
#
#   * UP_TO_DATE   — fork HEAD is already at upstream; rebase was a no-op.
#   * FAST_FORWARD — upstream moved but no local commits needed replaying;
#                    HEAD simply advanced.
#   * CLEAN        — upstream moved AND local commits were reapplied
#                    without conflict.
#   * CONFLICT     — replay paused with unresolved conflict markers;
#                    ``conflicted_files`` lists the offending paths.
#
# ``abort_rebase`` is idempotent: it never raises even when no rebase is
# in progress. ``conflicted_files`` lists paths reported as unmerged by
# ``git diff --name-only --diff-filter=U``. ``current_head`` is the
# trivial ``git rev-parse HEAD``.


class RebaseOutcome(enum.Enum):
    """Outcome of a :func:`start_rebase` invocation.

    Values are spelled exactly as documented in slice 006.
    """

    UP_TO_DATE = enum.auto()
    FAST_FORWARD = enum.auto()
    CLEAN = enum.auto()
    CONFLICT = enum.auto()


def current_head(repo: Path) -> str:
    """Return the SHA at ``HEAD`` of the Fork.

    Args:
        repo: Filesystem path to the Fork (a git working copy).

    Returns:
        The full SHA of ``HEAD``.

    Raises:
        GitError: If ``git rev-parse HEAD`` fails.
    """
    proc = _run_git(repo, "rev-parse", "HEAD")
    if proc.returncode != 0:
        raise GitError(
            f"git rev-parse HEAD failed in {repo}: " f"{proc.stderr.strip() or proc.stdout.strip()}"
        )
    return proc.stdout.strip()


def start_rebase(repo: Path, upstream_sha: str) -> RebaseOutcome:
    """Rebase the Fork's current branch onto ``upstream_sha``.

    The rebase is performed by ``git rebase <upstream_sha>`` and the
    return code + stdout/stderr are inspected to classify the outcome
    into one of the four :class:`RebaseOutcome` values.

    Args:
        repo: Filesystem path to the Fork (a git working copy).
        upstream_sha: The full upstream SHA to rebase onto.

    Returns:
        The :class:`RebaseOutcome` describing what happened.

    Raises:
        GitError: If ``git rev-parse`` or ``git rebase`` fails for a
            reason other than a normal conflict.
    """
    head_before = current_head(repo)

    proc = _run_git(repo, "rebase", upstream_sha)
    head_after = current_head(repo)
    combined = (proc.stdout or "") + "\n" + (proc.stderr or "")

    if proc.returncode == 0:
        # Distinguish UP_TO_DATE / FAST_FORWARD / CLEAN from success message.
        if "Already up to date." in combined or "is up to date." in combined:
            return RebaseOutcome.UP_TO_DATE
        if head_after == upstream_sha and head_after == head_before:
            # HEAD didn't move at all — fast-forward from identical SHA.
            return RebaseOutcome.UP_TO_DATE
        if head_after == upstream_sha:
            # HEAD advanced exactly to upstream — no local commits to replay.
            return RebaseOutcome.FAST_FORWARD
        # HEAD advanced AND local commits were replayed successfully.
        return RebaseOutcome.CLEAN

    # Non-zero exit. Conflicts return RebaseOutcome.CONFLICT (callers
    # decide whether to abort or drive LLM resolution). Anything else
    # is an opaque GitError.
    if _looks_like_conflict(combined):
        return RebaseOutcome.CONFLICT

    raise GitError(
        f"git rebase {upstream_sha} failed in {repo}: "
        f"{proc.stderr.strip() or proc.stdout.strip()}"
    )


def _looks_like_conflict(text: str) -> bool:
    """Return True if ``text`` looks like a rebase-conflict report.

    Git emits phrases like ``CONFLICT (content): Merge conflict in <file>``
    or ``error: could not apply <sha>...`` on a rebase pause. We use a
    small whitelist to avoid misclassifying unrelated errors.
    """
    markers = (
        "CONFLICT (",
        "could not apply",
        "Resolve all conflicts manually",
    )
    return any(marker in text for marker in markers)


def abort_rebase(repo: Path) -> None:
    """Abort an in-progress rebase; idempotent.

    Safe to call when no rebase is in progress — the function never
    raises. Detection is delegated to ``git rebase --abort``: when no
    rebase is in progress, git exits with 128 ("No rebase in progress?")
    and we swallow that specific case.

    Args:
        repo: Filesystem path to the Fork (a git working copy).
    """
    proc = _run_git(repo, "rebase", "--abort")
    if proc.returncode == 0:
        return
    combined = (proc.stderr or "") + "\n" + (proc.stdout or "")
    if "No rebase in progress" in combined or "no rebase in progress" in combined.lower():
        # Already clean — that's the documented idempotent behaviour.
        return
    # Anything else is a real failure.
    raise GitError(
        f"git rebase --abort failed in {repo}: " f"{proc.stderr.strip() or proc.stdout.strip()}"
    )


def conflicted_files(repo: Path) -> list[Path]:
    """List the paths with unresolved conflict markers.

    Uses ``git diff --name-only --diff-filter=U`` which lists files
    whose merge state is ``U`` (unmerged). Paths are returned absolute
    (rooted at ``repo``).

    Args:
        repo: Filesystem path to the Fork (a git working copy).

    Returns:
        A list of absolute :class:`Path` objects; empty when no rebase
        conflict is in progress.
    """
    proc = _run_git(repo, "diff", "--name-only", "--diff-filter=U")
    if proc.returncode != 0:
        raise GitError(
            f"git diff --name-only --diff-filter=U failed in {repo}: "
            f"{proc.stderr.strip() or proc.stdout.strip()}"
        )
    names = [line.strip() for line in proc.stdout.splitlines() if line.strip()]
    return [Path(repo / name).resolve() for name in names]


__all__ = [
    "RebaseOutcome",
    "abort_rebase",
    "conflicted_files",
    "current_head",
    "fetch_upstream",
    "list_retained_images",
    "previous_image_sha",
    "prune_images",
    "start_rebase",
    "tag_image",
]
