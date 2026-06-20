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

Slice 008 will add the rebase helpers.
"""

from __future__ import annotations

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


__all__ = [
    "fetch_upstream",
    "tag_image",
    "list_retained_images",
    "prune_images",
    "previous_image_sha",
]
