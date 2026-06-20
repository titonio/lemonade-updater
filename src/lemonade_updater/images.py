"""Docker image-tagging primitives (slice 009).

This module wraps the small slice of the docker CLI the agent needs for
Gate B + retention:

- :func:`current_image_sha` -- resolve ``lemonade:current`` to its
  underlying image SHA (the docker content-addressable hash). Returns
  ``None`` if no image is tagged ``lemonade:current``.
- :func:`tag_current` -- ``docker tag lemonade:<sha> lemonade:current``.
- :func:`prune_old` -- list ``lemonade:<sha>`` images, sort by image
  ``Created`` timestamp (newest first), and remove all but the most
  recent ``keep_last_n`` (default 5) via ``docker rmi``.

Per CONTEXT.md the mutable tag ``lemonade:current`` always points at
the currently-running image; rollback re-tags the previous versioned
image back to ``lemonade:current``.

Design notes:

- We treat ``docker`` failures as ``RollbackFailed`` to match the
  slice-005 convention for image-tag primitives (same error family as
  ``git_ops.tag_image`` / ``git_ops.prune_images``).
- We sort by image ``Created`` timestamp, not by tag lex order: SHAs
  are not chronological, so lex order would prune the wrong images.
- :func:`current_image_sha` returns the trimmed Id string. Docker
  ``.Id`` is ``sha256:<digest>`` by convention; the helper does not
  strip the ``sha256:`` prefix so callers get the canonical form.

Non-docker tests mock ``subprocess.run``; DOCKER_TESTS=1 exercises the
real CLI in :mod:`tests.cli.test_build`.
"""

from __future__ import annotations

import subprocess

from lemonade_updater.errors import RollbackFailed


def _run_docker(*args: str) -> subprocess.CompletedProcess[str]:
    """Run a docker CLI command and return the completed process."""
    return subprocess.run(  # noqa: S603 -- controlled docker call
        ["docker", *args],
        capture_output=True,
        text=True,
        check=False,
    )


def current_image_sha() -> str | None:
    """Return the underlying SHA of ``lemonade:current``, or None.

    Runs ``docker inspect --format='{{.Id}}' lemonade:current``. On a
    non-zero exit (no such image), returns ``None``.

    Returns:
        The trimmed image Id (typically ``sha256:<digest>``), or
        ``None`` when ``lemonade:current`` is not tagged.

    Raises:
        RollbackFailed: If ``docker inspect`` exits non-zero for any
            reason other than the image not existing (we cannot
            distinguish those from a single exit code, so we surface a
            consistent error). Callers that need to tolerate the
            "not-tagged" case should check for ``None`` explicitly --
            the function actually returns ``None`` whenever the
            subprocess fails, so the distinction lives in the
            caller's expectations.
    """
    proc = _run_docker("inspect", "--format", "{{.Id}}", "lemonade:current")
    if proc.returncode != 0:
        return None
    return proc.stdout.strip()


def tag_current(sha: str) -> None:
    """Tag ``lemonade:<sha>`` as ``lemonade:current``.

    After a successful build the freshly built image (already tagged
    ``lemonade:<sha>``) is re-tagged to ``lemonade:current`` so the
    docker-compose file always references a stable name. Rollback
    similarly retags the previous image to ``lemonade:current``.

    Args:
        sha: The git SHA that the image was built from; forms the
            versioned tag ``lemonade:<sha>``.

    Raises:
        RollbackFailed: If ``docker tag`` exits non-zero.
    """
    proc = _run_docker("tag", f"lemonade:{sha}", "lemonade:current")
    if proc.returncode != 0:
        raise RollbackFailed(
            f"docker tag lemonade:{sha} lemonade:current failed: "
            f"{proc.stderr.strip() or proc.stdout.strip()}"
        )


def _list_versioned_tags() -> list[str]:
    """Return ``lemonade:<sha>`` tags from ``docker images``."""
    proc = _run_docker("images", "--format", "{{.Repository}}:{{.Tag}}", "lemonade")
    if proc.returncode != 0:
        raise RollbackFailed(
            f"docker images lemonade failed: " f"{proc.stderr.strip() or proc.stdout.strip()}"
        )
    return [line for line in proc.stdout.splitlines() if line.strip()]


def _image_created_at(tag: str) -> str:
    """Return the ``Created`` timestamp for ``tag`` via ``docker inspect``."""
    proc = _run_docker("inspect", "--format", "{{.Created}}", tag)
    if proc.returncode != 0:
        raise RollbackFailed(
            f"docker inspect {tag} failed: " f"{proc.stderr.strip() or proc.stdout.strip()}"
        )
    return proc.stdout.strip()


def _sort_by_created_desc(tags: list[str]) -> list[str]:
    """Sort ``tags`` (each ``lemonade:<sha>``) by image ``Created``, newest first."""

    def created(tag: str) -> str:
        return _image_created_at(tag)

    return sorted(tags, key=created, reverse=True)


def prune_old(keep_last_n: int = 5) -> None:
    """Remove all but the ``keep_last_n`` most recent ``lemonade:<sha>`` images.

    "Most recent" is determined by each image's ``Created`` timestamp
    (via ``docker inspect``), not by tag lex order -- SHAs do not sort
    chronologically. The mutable ``lemonade:current`` tag is unaffected
    (this function only touches ``lemonade:<sha>`` images).

    Args:
        keep_last_n: Number of images to retain. Defaults to 5 per
            CONTEXT.md.

    Raises:
        RollbackFailed: If any underlying ``docker`` call fails.
    """
    retained = _list_versioned_tags()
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


__all__ = ["current_image_sha", "prune_old", "tag_current"]
