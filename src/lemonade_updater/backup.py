"""Backup and Rollback primitives for the Fork's branch state.

Per CONTEXT.md, a Backup captures both the running Docker image
(``lemonade:<sha>``) and the Fork's branch state
(``refs/lemonade-updater/backup-<ts>`` plus a git bundle). A
Rollback restores both.

This module owns the branch-state side of that contract:

- :func:`capture_backup` snapshots the Fork's current HEAD into a
  named ref and a git bundle file.
- :func:`restore_backup` resets the Fork back to a previously
  captured ref.

The image-tag side (``tag_image``, ``list_retained_images``,
``prune_images``, ``previous_image_sha``) lives in
:mod:`lemonade_updater.git_ops` per the slice-005 acceptance criteria
and is re-exported here so callers have a single import surface for
backup + rollback.
"""

from __future__ import annotations

import subprocess
import time
from pathlib import Path

from pydantic import BaseModel

from lemonade_updater.errors import RollbackFailed
from lemonade_updater.git_ops import (  # noqa: F401 -- re-exported for callers
    list_retained_images,
    previous_image_sha,
    prune_images,
    tag_image,
)


class BackupRef(BaseModel):
    """A captured Backup of the Fork's branch state.

    Attributes:
        ref_name: The fully qualified ref name pointing at the
            captured commit, e.g. ``refs/lemonade-updater/backup-1718...``.
        bundle_path: Absolute filesystem path to the git bundle file
            holding the same commit history. Lives under
            ``.lemonade-updater/backups/<timestamp>.bundle`` inside
            the Fork.
        timestamp: Unix seconds at which the Backup was captured.
            Used as the unique suffix for ref name and bundle file.
    """

    ref_name: str
    bundle_path: Path
    timestamp: int


def _run_git(repo: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(  # noqa: S603 -- controlled git call
        ["git", *args],
        cwd=repo,
        capture_output=True,
        text=True,
        check=False,
    )


def capture_backup(repo_path: Path) -> BackupRef:
    """Capture a Backup of the Fork's current HEAD.

    Creates a ref ``refs/lemonade-updater/backup-<unix-ts>`` pointing
    at ``HEAD`` and writes a git bundle of the same history to
    ``.lemonade-updater/backups/<ts>.bundle`` inside the Fork. The
    bundle directory is created if missing.

    Args:
        repo_path: Filesystem path to the Fork (a git working copy).

    Returns:
        A :class:`BackupRef` capturing the ref name, bundle path, and
        timestamp. The bundle is guaranteed to exist on disk when
        this function returns successfully.

    Raises:
        RollbackFailed: If any of the underlying ``git`` operations
            fail.
    """
    timestamp = int(time.time())
    ref_name = f"refs/lemonade-updater/backup-{timestamp}"
    bundle_dir = repo_path / ".lemonade-updater" / "backups"
    bundle_path = bundle_dir / f"{timestamp}.bundle"

    bundle_dir.mkdir(parents=True, exist_ok=True)

    # Resolve HEAD so we can pin the ref regardless of any in-progress
    # operation. If HEAD is unborn (empty repo), capture_backup fails
    # loudly rather than silently writing an empty bundle.
    head_proc = _run_git(repo_path, "rev-parse", "HEAD")
    if head_proc.returncode != 0:
        raise RollbackFailed(
            f"git rev-parse HEAD failed in {repo_path}: "
            f"{head_proc.stderr.strip() or head_proc.stdout.strip()}"
        )
    head_sha = head_proc.stdout.strip()

    update_proc = _run_git(repo_path, "update-ref", ref_name, head_sha)
    if update_proc.returncode != 0:
        raise RollbackFailed(
            f"git update-ref {ref_name} {head_sha} failed in {repo_path}: "
            f"{update_proc.stderr.strip() or update_proc.stdout.strip()}"
        )

    # Write the bundle of the captured ref.
    bundle_proc = _run_git(repo_path, "bundle", "create", str(bundle_path), ref_name)
    if bundle_proc.returncode != 0:
        raise RollbackFailed(
            f"git bundle create {bundle_path} {ref_name} failed in {repo_path}: "
            f"{bundle_proc.stderr.strip() or bundle_proc.stdout.strip()}"
        )

    return BackupRef(ref_name=ref_name, bundle_path=bundle_path, timestamp=timestamp)


def restore_backup(repo_path: Path, ref: BackupRef) -> None:
    """Restore the Fork to a previously captured Backup.

    Runs ``git reset --hard <ref_name>``. If HEAD is already at the
    backup ref, the reset is skipped (no-op). The bundle file being
    absent (already pruned) is also fine: the ref alone is sufficient
    to reset the working tree.

    Args:
        repo_path: Filesystem path to the Fork.
        ref: The :class:`BackupRef` previously returned by
            :func:`capture_backup`.

    Raises:
        RollbackFailed: If ``git rev-parse`` or ``git reset --hard``
            fails.
    """
    head_proc = _run_git(repo_path, "rev-parse", "HEAD")
    if head_proc.returncode != 0:
        raise RollbackFailed(
            f"git rev-parse HEAD failed in {repo_path}: "
            f"{head_proc.stderr.strip() or head_proc.stdout.strip()}"
        )

    ref_target_proc = _run_git(repo_path, "rev-parse", ref.ref_name)
    if ref_target_proc.returncode != 0:
        raise RollbackFailed(
            f"git rev-parse {ref.ref_name} failed in {repo_path}: "
            f"{ref_target_proc.stderr.strip() or ref_target_proc.stdout.strip()}"
        )

    if head_proc.stdout.strip() == ref_target_proc.stdout.strip():
        # Already at the backup ref; nothing to do.
        return

    reset_proc = _run_git(repo_path, "reset", "--hard", ref.ref_name)
    if reset_proc.returncode != 0:
        raise RollbackFailed(
            f"git reset --hard {ref.ref_name} failed in {repo_path}: "
            f"{reset_proc.stderr.strip() or reset_proc.stdout.strip()}"
        )


__all__ = [
    "BackupRef",
    "capture_backup",
    "restore_backup",
    "tag_image",
    "list_retained_images",
    "prune_images",
    "previous_image_sha",
]
