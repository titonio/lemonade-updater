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
        success: ``True`` if staging + commit succeeded; ``False`` if
            staging failed (preflight path).
        version: The version string read from ``contrib/rocmfp4/version.txt``
            after a successful staging. ``None`` on failure.
        rocmfp4_sha: The upstream ROCmFP4 SHA recorded in the commit
            body. ``None`` on failure.
    """

    success: bool
    version: str | None
    rocmfp4_sha: str | None


def _read_version(repo_path: Path) -> str:
    """Read ``contrib/rocmfp4/version.txt`` and return the trimmed contents."""
    version_file = repo_path / CONTRIB_ROCMFP4_DIR / "version.txt"
    return version_file.read_text(encoding="utf-8").strip()


def _update_backend_versions_json(repo_path: Path, new_version: str) -> None:
    """Write ``new_version`` into ``backend_versions.json`` ``llamacpp-rocmfp4.rocm``."""
    backend_versions_path = repo_path / BACKEND_VERSIONS_JSON
    data = json.loads(backend_versions_path.read_text(encoding="utf-8"))
    key0, key1 = ROCMFP4_VERSION_KEY
    data.setdefault(key0, {})[key1] = new_version
    backend_versions_path.write_text(
        json.dumps(data, indent=2) + "\n", encoding="utf-8"
    )


def _clear_contrib(repo_path: Path) -> None:
    """Remove every file under ``contrib/rocmfp4/`` but keep the directory."""
    contrib_dir = repo_path / CONTRIB_ROCMFP4_DIR
    if not contrib_dir.exists():
        return
    for child in contrib_dir.iterdir():
        if child.is_dir():
            import shutil

            shutil.rmtree(child)
        else:
            child.unlink()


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

    proc = _run(
        ["bash", str(BUILD_AND_STAGE_SCRIPT)], cwd=repo_path
    )
    if proc.returncode != 0:
        emit(
            "preflight_failed",
            level="error",
            stage="rocmfp4_stage",
            exit_code=proc.returncode,
            stderr_tail=(proc.stderr or "")[-512:],
        )
        _clear_contrib(repo_path)
        return StageResult(success=False, version=None, rocmfp4_sha=None)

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
        return StageResult(success=False, version=None, rocmfp4_sha=None)

    _update_backend_versions_json(repo_path, version)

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
        return StageResult(success=False, version=None, rocmfp4_sha=None)

    commit_proc = _run(
        [
            "git",
            "-c",
            f"user.name={BUMP_AUTHOR_NAME}",
            "-c",
            f"user.email={BUMP_AUTHOR_EMAIL}",
            "commit",
            "-m",
            subject,
            "-m",
            body,
        ],
        cwd=repo_path,
    )
    if commit_proc.returncode != 0:
        emit(
            "preflight_failed",
            level="error",
            stage="rocmfp4_stage",
            error=f"git commit failed: {commit_proc.stderr.strip() or commit_proc.stdout.strip()}",
        )
        _clear_contrib(repo_path)
        return StageResult(success=False, version=None, rocmfp4_sha=None)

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
    "ROCMFP4_VERSION_KEY",
    "StageResult",
    "stage",
]
