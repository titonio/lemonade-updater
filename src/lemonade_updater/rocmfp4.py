"""ROCmFP4 staging + auto-bump (slice 018).

Per CONTEXT.md and ADR-0005/0006, every Run pulls the current
``mtp-rocmfp4-strix`` HEAD from ``charlie12345/rocmfp4-llama``, stages
the resulting artifacts into ``contrib/rocmfp4/``, and authors a
``chore(rocmfp4): bump to <version>`` commit on the fork's branch head
that updates ``src/cpp/resources/backend_versions.json``
``llamacpp-rocmfp4.rocm`` so the Dockerfile's
``install_from_github()`` consistency check passes.

The orchestrator invokes :func:`stage` between LLM conflict resolution
and Gate A. On failure: clear ``contrib/rocmfp4/*``, record
``outcome=failed stage=preflight``, exit 1, **no Rollback** (the
container never came up).
"""

from __future__ import annotations

import json
import subprocess
from dataclasses import dataclass
from pathlib import Path

from lemonade_updater.log import emit

# Path to the upstream build script, relative to the lemonade repo root.
BUILD_AND_STAGE_SCRIPT = Path("scripts/build-llamacpp-rocmfp4/build-and-stage.sh")

# Path to the staged artifacts, relative to the lemonade repo root.
CONTRIB_ROCMFP4_DIR = Path("contrib/rocmfp4")

# Default rocmfp4 upstream (per docs/build-end-to-end.md step 1).
DEFAULT_ROCMFP4_REPO = "https://github.com/charlie12345/rocmfp4-llama.git"
DEFAULT_ROCMFP4_BRANCH = "mtp-rocmfp4-strix"

# Path to the backend_versions.json resource, relative to the lemonade repo root.
BACKEND_VERSIONS_JSON = Path("src/cpp/resources/backend_versions.json")

# JSON path inside backend_versions.json that holds the rocmfp4 backend
# version checked at install time by ``install_from_github()``.
ROCMFP4_VERSION_KEY = ("llamacpp-rocmfp4", "rocm")

# Agent identity for the auto-bump commit (per ADR-0005).
BUMP_AUTHOR_NAME = "lemonade-updater"
BUMP_AUTHOR_EMAIL = "lemonade-updater@localhost"

# Subject line for the auto-bump commit.
BUMP_COMMIT_SUBJECT_FMT = "chore(rocmfp4): bump to {version}"


@dataclass(frozen=True)
class StageResult:
    """The outcome of one :func:`stage` invocation.

    Attributes:
        success: ``True`` if staging + commit succeeded (or was a
            no-op because the staged version already matches HEAD);
            ``False`` if staging failed (preflight path).
        version: The version string read from ``contrib/rocmfp4/version.txt``
            after a successful staging. ``None`` on failure.
        rocmfp4_sha: The upstream ROCmFP4 SHA recorded in the commit
            body. ``None`` on failure.
        committed: ``True`` if a new bump commit was authored; ``False``
            if the orchestrator detected "nothing to commit" (the
            staged ``backend_versions.json`` value already matched
            HEAD). Always ``False`` on failure. Useful for the
            orchestrator's log surface to distinguish a fresh bump
            from a no-op bump.
    """

    success: bool
    version: str | None
    rocmfp4_sha: str | None
    committed: bool = True


def _read_version(repo_path: Path) -> str:
    """Read ``contrib/rocmfp4/version.txt`` and return the trimmed contents."""
    version_file = repo_path / CONTRIB_ROCMFP4_DIR / "version.txt"
    return version_file.read_text(encoding="utf-8").strip()


def _read_current_version(repo_path: Path) -> str | None:
    """Read the current rocmfp4 pin from backend_versions.json, or ``None``."""
    backend_versions_path = repo_path / BACKEND_VERSIONS_JSON
    try:
        data = json.loads(backend_versions_path.read_text(encoding="utf-8"))
    except (FileNotFoundError, json.JSONDecodeError):
        return None
    key0, key1 = ROCMFP4_VERSION_KEY
    return data.get(key0, {}).get(key1)


def fetch_upstream_sha(
    repo: str = DEFAULT_ROCMFP4_REPO,
    branch: str = DEFAULT_ROCMFP4_BRANCH,
    *,
    timeout_seconds: int = 30,
) -> str | None:
    """Return the HEAD SHA of the rocmfp4 upstream branch, or ``None`` on error.

    Uses ``git ls-remote`` to query the upstream without cloning. The
    returned SHA is what the orchestrator records as
    ``rocmfp4_sha_after`` in ``state.db`` so operators can map a given
    ``lemonade:<git-sha>`` image back to the rocmfp4 commit that
    produced it. Errors (network, auth, missing repo) return ``None``
    and emit a log warning -- the orchestrator falls back to
    ``"(unknown)"`` rather than failing the whole Run.
    """
    proc = subprocess.run(  # noqa: S603 -- controlled git call
        ["git", "ls-remote", repo, f"refs/heads/{branch}"],
        capture_output=True,
        text=True,
        check=False,
        timeout=timeout_seconds,
    )
    if proc.returncode != 0:
        emit(
            "rocmfp4_upstream_sha_lookup_failed",
            level="warning",
            repo=repo,
            branch=branch,
            stderr_tail=(proc.stderr or "")[-256:],
        )
        return None
    # Output format: "<sha>\trefs/heads/<branch>"
    for line in (proc.stdout or "").splitlines():
        parts = line.split()
        if len(parts) >= 2 and parts[1] == f"refs/heads/{branch}":
            return parts[0]
    return None


def _update_backend_versions_json(repo_path: Path, new_version: str) -> None:
    """Write ``new_version`` into ``backend_versions.json`` ``llamacpp-rocmfp4.rocm``."""
    backend_versions_path = repo_path / BACKEND_VERSIONS_JSON
    data = json.loads(backend_versions_path.read_text(encoding="utf-8"))
    key0, key1 = ROCMFP4_VERSION_KEY
    data.setdefault(key0, {})[key1] = new_version
    backend_versions_path.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")


def _clear_contrib(repo_path: Path) -> None:
    """Remove every file under ``contrib/rocmfp4/`` and restore tracked state.

    The upstream ``build-and-stage.sh`` does ``rm -rf "$CONTRIB"/*`` before
    staging. If the script fails between that rm and the staging writes,
    ``contrib/rocmfp4/`` is left empty -- and if those files were tracked
    in git, ``git status`` now reports them all as deleted, which blocks
    the next rebase with "You have unstaged changes."

    The orchestrator therefore restores tracked files via
    ``git checkout HEAD -- <path>`` after wiping the directory. Untracked
    files stay deleted (they were never going to be committed), and the
    index is left clean so the next rebase can proceed.
    """
    contrib_dir = repo_path / CONTRIB_ROCMFP4_DIR
    if contrib_dir.exists():
        for child in contrib_dir.iterdir():
            if child.is_dir():
                import shutil

                shutil.rmtree(child)
            else:
                child.unlink()
    restore = _run(
        ["git", "checkout", "HEAD", "--", str(CONTRIB_ROCMFP4_DIR)],
        cwd=repo_path,
    )
    if restore.returncode != 0:
        emit(
            "preflight_restore_failed",
            level="warning",
            stderr_tail=(restore.stderr or "")[-256:],
        )


def _run(cmd: list[str], *, cwd: Path) -> subprocess.CompletedProcess[str]:
    return subprocess.run(  # noqa: S603 -- controlled shell call
        cmd,
        cwd=cwd,
        capture_output=True,
        text=True,
        check=False,
    )


def stage(
    repo_path: Path,
    *,
    rocmfp4_upstream_sha: str | None = None,
    enabled: bool = True,
) -> StageResult:
    """Run ROCmFP4 staging + auto-bump on ``repo_path``.

    Sequence:

    1. Invoke ``scripts/build-llamacpp-rocmfp4/build-and-stage.sh``
       (without ``--use-local``) via ``subprocess.run``.
    2. Read ``contrib/rocmfp4/version.txt``.
    3. Update ``src/cpp/resources/backend_versions.json``
       ``llamacpp-rocmfp4.rocm`` with the new version.
    4. Author a ``chore(rocmfp4): bump to <version>`` commit with the
       agent identity and the upstream SHA in the commit body.

    On failure (any step non-zero exit, missing version.txt, etc.):
    clear ``contrib/rocmfp4/*``, emit ``event=preflight_failed``, and
    return ``StageResult(success=False)``.

    When ``enabled`` is ``False`` the function short-circuits and
    returns a synthetic ``StageResult(success=True, version=None,
    rocmfp4_sha=None)`` without invoking the upstream script or
    touching the repo. This is the default-off posture for
    deployments that haven't opted into the ROCmFP4 pipeline.

    Args:
        repo_path: The lemonade repo root (the Fork). Must contain
            ``scripts/build-llamacpp-rocmfp4/build-and-stage.sh``.
        rocmfp4_upstream_sha: The rocmfp4 upstream HEAD SHA at staging
            time. When provided, the value is included in the commit
            body so operators can map ``lemonade:<sha>`` images back to
            the rocmfp4 commit that produced them. ``None`` falls back
            to ``"(unknown)"`` so the commit body stays non-empty.
        enabled: When ``False``, skip the step entirely and return a
            synthetic success with no version. Defaults to ``True``
            for unit-test isolation; the orchestrator passes the
            ``Config.rocmfp4.enabled`` flag.

    Returns:
        A :class:`StageResult`. ``success=True`` with ``version`` and
        ``rocmfp4_sha`` populated on success; ``success=False`` with
        ``None`` fields on failure. When ``enabled=False`` returns
        ``success=True`` with both fields ``None``.
    """
    if not enabled:
        return StageResult(success=True, version=None, rocmfp4_sha=None)

    proc = _run(["bash", str(BUILD_AND_STAGE_SCRIPT)], cwd=repo_path)
    if proc.returncode != 0:
        emit(
            "preflight_failed",
            level="error",
            stage="rocmfp4_stage",
            exit_code=proc.returncode,
            stderr_tail=(proc.stderr or "")[-512:],
        )
        _clear_contrib(repo_path)
        return StageResult(success=False, version=None, rocmfp4_sha=None, committed=False)

    try:
        version = _read_version(repo_path)
    except FileNotFoundError:
        emit(
            "preflight_failed",
            level="error",
            stage="rocmfp4_stage",
            error="contrib/rocmfp4/version.txt missing after staging",
        )
        _clear_contrib(repo_path)
        return StageResult(success=False, version=None, rocmfp4_sha=None, committed=False)

    upstream_sha = rocmfp4_upstream_sha or "(unknown)"

    # The upstream tip maps to the same version string the fork already
    # pins. Re-extraction from the image has no business polluting the
    # tree with byte-identical-or-newer binaries the fork doesn't track,
    # so discard them and report a clean no-op.
    if _read_current_version(repo_path) == version:
        _run(["git", "clean", "-fd", str(CONTRIB_ROCMFP4_DIR)], cwd=repo_path)
        _run(["git", "checkout", "--", str(CONTRIB_ROCMFP4_DIR)], cwd=repo_path)
        return StageResult(
            success=True,
            version=version,
            rocmfp4_sha=upstream_sha,
            committed=False,
        )

    _update_backend_versions_json(repo_path, version)

    # The build script's `rm -rf "$CONTRIB"/*` + extract doesn't fully
    # clean the contrib tree: ROCm runtime libraries generate files
    # like ``rocm-libs/.hipInfo`` and ``rocm-libs/cmake/`` on first
    # load, and those are untracked. If left in place, ``git commit``
    # below exits 1 with "nothing added to commit but untracked files
    # present", which would falsely trigger the preflight-failure
    # path. Clean untracked files in contrib/rocmfp4/ before staging
    # the bump commit.
    clean_proc = _run(
        ["git", "clean", "-fd", str(CONTRIB_ROCMFP4_DIR)],
        cwd=repo_path,
    )
    if clean_proc.returncode != 0:
        emit(
            "preflight_failed",
            level="error",
            stage="rocmfp4_stage",
            error=f"git clean failed: {clean_proc.stderr.strip() or clean_proc.stdout.strip()}",
        )
        _clear_contrib(repo_path)
        return StageResult(success=False, version=None, rocmfp4_sha=None, committed=False)

    upstream_sha = rocmfp4_upstream_sha or "(unknown)"
    subject = BUMP_COMMIT_SUBJECT_FMT.format(version=version)
    body = f"rocmfp4 upstream: {upstream_sha}"

    commit_cmd = [
        "git",
        "-c",
        f"user.name={BUMP_AUTHOR_NAME}",
        "-c",
        f"user.email={BUMP_AUTHOR_EMAIL}",
        "add",
        "--",
        str(BACKEND_VERSIONS_JSON),
    ]
    add_proc = _run(commit_cmd, cwd=repo_path)
    if add_proc.returncode != 0:
        emit(
            "preflight_failed",
            level="error",
            stage="rocmfp4_stage",
            error=f"git add failed: {add_proc.stderr.strip() or add_proc.stdout.strip()}",
        )
        _clear_contrib(repo_path)
        return StageResult(success=False, version=None, rocmfp4_sha=None, committed=False)

    commit_proc = _run(
        [
            "git",
            "-c",
            f"user.name={BUMP_AUTHOR_NAME}",
            "-c",
            f"user.email={BUMP_AUTHOR_EMAIL}",
            "commit",
            "--no-verify",
            "-m",
            subject,
            "-m",
            body,
        ],
        cwd=repo_path,
    )
    if commit_proc.returncode != 0:
        # Treat "nothing to commit, working tree clean" OR "nothing
        # added to commit but untracked files present" as a successful
        # no-op -- happens when the staged ``backend_versions.json``
        # value already matches HEAD (the rocmfp4 upstream tip
        # produced the same version string the fork already had). The
        # ``git clean`` step above should make the second message
        # unreachable in practice, but we cover both for safety.
        combined = (commit_proc.stdout or "") + (commit_proc.stderr or "")
        if "nothing to commit" in combined or "nothing added to commit" in combined:
            return StageResult(
                success=True,
                version=version,
                rocmfp4_sha=upstream_sha,
                committed=False,
            )
        emit(
            "preflight_failed",
            level="error",
            stage="rocmfp4_stage",
            error=f"git commit failed: {commit_proc.stderr.strip() or commit_proc.stdout.strip()}",
        )
        _clear_contrib(repo_path)
        return StageResult(success=False, version=None, rocmfp4_sha=None, committed=False)

    emit(
        "rocmfp4_bumped",
        version=version,
        rocmfp4_upstream_sha=upstream_sha,
    )
    return StageResult(success=True, version=version, rocmfp4_sha=upstream_sha)


__all__ = [
    "BACKEND_VERSIONS_JSON",
    "BUMP_AUTHOR_EMAIL",
    "BUMP_AUTHOR_NAME",
    "BUMP_COMMIT_SUBJECT_FMT",
    "BUILD_AND_STAGE_SCRIPT",
    "CONTRIB_ROCMFP4_DIR",
    "DEFAULT_ROCMFP4_BRANCH",
    "DEFAULT_ROCMFP4_REPO",
    "ROCMFP4_VERSION_KEY",
    "StageResult",
    "fetch_upstream_sha",
    "stage",
]
