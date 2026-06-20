---
date: 2026-06-20
sequence: 005
slug: backup-and-rollback-primitives
status: implemented
parent: 2026-06-20-001-lemonade-updater-prd
commit: fcb18af
---

# Backup + rollback primitives

## Parent

Parent PRD: `~/.hermes/plans/2026-06-20-001-lemonade-updater-prd.md` (lemonade-updater).

## What to build

The image-tag and branch-state backup/restore primitives that the
rebase loop will use. Not yet wired into the `run` workflow — that's
slice 7.

- `backup.py` (new module) with:
  - `capture_backup(repo_path: Path) -> BackupRef` — creates
    `refs/lemonade-updater/backup-<unix-ts>` pointing at the fork's
    current HEAD, writes a git bundle to `.lemonade-updater/backups/<ts>.bundle`,
    returns a `BackupRef` Pydantic model with the ref name, bundle path,
    and timestamp.
  - `restore_backup(repo_path: Path, ref: BackupRef)` — `git reset --hard`
    to the backup ref, verify the bundle exists, no-op if the bundle is
    already up-to-date. Raises `RollbackFailed` on error.
- Image-tag primitives (Python wrappers around subprocess, not yet
  invoked from `run`):
  - `tag_image(sha: str) -> None` — `docker tag lemonade:<sha> lemonade:current`.
  - `list_retained_images() -> list[str]` — list existing
    `lemonade:<sha>` tags.
  - `prune_images(keep_last_n: int = 5)` — remove all but the N most
    recent `lemonade:<sha>` images.
  - `previous_image_sha() -> str | None` — read the most recent
    `lemonade:<sha>` image, return its SHA. Used by rollback.
- Tests:
  - `tests/cli/test_backup.py::test_capture_and_restore_round_trip` —
    create a fake repo with two commits, capture, advance HEAD, restore,
    assert HEAD matches the captured ref.
  - `tests/cli/test_backup.py::test_bundle_written` — capture, assert
    bundle file exists at the expected path.
  - Docker tests are gated behind a `DOCKER_TESTS=1` env var so the
    test suite passes on hosts without docker; the slice ships with
    unit-level mocking of subprocess so the round-trip is testable
    without docker.

A completed slice is demoable by importing the backup module and
exercising the round-trip programmatically against a temp git repo.

## Acceptance criteria

- [ ] `backup.py` exports `capture_backup` and `restore_backup` with the
      signatures above.
- [ ] `git_ops.py` exports `tag_image`, `list_retained_images`,
      `prune_images`, `previous_image_sha`.
- [ ] Round-trip test passes: capture → mutate → restore → assert
      pre-mutation state.
- [ ] Bundle file is written and survives a `git reset --hard` (verified
      by the test).
- [ ] Prune test: with 7 images, `prune_images(keep_last_n=5)` leaves
      exactly 5 (gated behind `DOCKER_TESTS=1`).
- [ ] All tests pass on a host without docker (mocked subprocess).

## Blocked by

- `2026-06-20-002-project-bootstrap-and-cli-infra`