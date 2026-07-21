"""Tests for slice 018: ROCmFP4 staging step + auto-bump.

The orchestrator must invoke ``scripts/build-llamacpp-rocmfp4/build-and-stage.sh``
on the lemonade repo between LLM conflict resolution and Gate A. On
success it reads ``contrib/rocmfp4/version.txt``, writes the new value
into ``src/cpp/resources/backend_versions.json``
``llamacpp-rocmfp4.rocm``, and authors a
``chore(rocmfp4): bump to <version>`` commit on the fork's branch head.

On preflight failure: clear ``contrib/rocmfp4/*``, record
``outcome=failed stage=preflight``, exit 1, **no Rollback**.

Cycles:

- Cycle 1: ``rocmfp4_stage.run`` invokes ``build-and-stage.sh`` via
  ``subprocess.run`` with the right cwd.
- Cycle 2: Successful staging reads ``contrib/rocmfp4/version.txt`` and
  returns the version string.
- Cycle 3: ``backend_versions.json`` is updated with the new version
  string read from ``version.txt``.
- Cycle 4: The bump commit is authored with the right message + identity.
- Cycle 5: On staging failure, ``contrib/rocmfp4/*`` is removed and the
  function returns a preflight failure (no Rollback).
- Cycle 6: ``run_workflow`` calls ``rocmfp4_stage`` between resolve and
  Gate A (verified by mocked-subprocess call order).
- Cycle 7: ``_SYSTEM_PROMPT`` contains the targeted addition for
  ``backend_versions.json`` and ``contrib/rocmfp4/`` (snapshot).
- Cycle 8: Existing Gate A failure path still fires Rollback
  (regression).
"""

from __future__ import annotations

import json
import sqlite3
import subprocess
from pathlib import Path
from typing import Any, cast
from unittest.mock import patch

from lemonade_updater import rocmfp4


def _fake_completed(
    returncode: int = 0, stdout: str = "", stderr: str = ""
) -> subprocess.CompletedProcess[str]:
    return subprocess.CompletedProcess(args=[], returncode=returncode, stdout=stdout, stderr=stderr)


# ----------------------------------------------------------------------
# Cycle 1: rocmfp4_stage.run invokes build-and-stage.sh with right cwd.
# ----------------------------------------------------------------------


def test_rocmfp4_stage_run_invokes_build_and_stage_shell(tmp_path: Path) -> None:
    """``rocmfp4_stage.run`` shells out to ``build-and-stage.sh`` from the lemonade repo."""
    fork = tmp_path / "fork"
    fork.mkdir()
    calls: list[dict[str, Any]] = []

    def fake_run(cmd: list[str], *args: Any, **kwargs: Any) -> Any:
        calls.append({"cmd": cmd, "cwd": kwargs.get("cwd"), "env": kwargs.get("env")})
        return _fake_completed(returncode=0, stdout="", stderr="")

    with patch.object(subprocess, "run", side_effect=fake_run):
        rocmfp4.stage(fork)

    assert calls, "subprocess.run was never called"
    call = calls[0]
    cmd = call["cmd"]
    # The script path is the second positional arg.
    assert cmd[0] == "bash"
    assert cmd[1] == "scripts/build-llamacpp-rocmfp4/build-and-stage.sh"
    # No --use-local (default mode = clone in Docker).
    assert "--use-local" not in cmd
    # cwd is the fork (lemonade repo root).
    assert call["cwd"] == fork


# ----------------------------------------------------------------------
# Cycle 2: read contrib/rocmfp4/version.txt after staging.
# ----------------------------------------------------------------------


def test_rocmfp4_stage_run_returns_version_from_file(tmp_path: Path) -> None:
    """After staging, ``stage`` returns the version string from version.txt."""
    fork = tmp_path / "fork"
    fork.mkdir()
    contrib = fork / "contrib" / "rocmfp4"
    contrib.mkdir(parents=True)
    (contrib / "version.txt").write_text("b1299\n", encoding="utf-8")
    resources = fork / "src" / "cpp" / "resources"
    resources.mkdir(parents=True)
    (resources / "backend_versions.json").write_text(
        json.dumps({"llamacpp-rocmfp4": {"rocm": "old"}}) + "\n",
        encoding="utf-8",
    )

    def fake_run(cmd: list[str], *args: Any, **kwargs: Any) -> Any:
        return _fake_completed(returncode=0, stdout="", stderr="")

    with patch.object(subprocess, "run", side_effect=fake_run):
        result = rocmfp4.stage(fork)

    assert result.success is True
    assert result.version == "b1299"


# ----------------------------------------------------------------------
# Cycle 3: update backend_versions.json with the new version.
# ----------------------------------------------------------------------


def test_rocmfp4_stage_run_updates_backend_versions_json(tmp_path: Path) -> None:
    """The new version is written to ``backend_versions.json`` ``llamacpp-rocmfp4.rocm``."""
    fork = tmp_path / "fork"
    fork.mkdir()
    contrib = fork / "contrib" / "rocmfp4"
    contrib.mkdir(parents=True)
    (contrib / "version.txt").write_text("b1300\n", encoding="utf-8")
    resources = fork / "src" / "cpp" / "resources"
    resources.mkdir(parents=True)
    backend_versions = resources / "backend_versions.json"
    backend_versions.write_text(
        json.dumps(
            {
                "llamacpp": {"vulkan": "b9632"},
                "llamacpp-rocmfp4": {"rocm": "b1293"},
            }
        )
        + "\n",
        encoding="utf-8",
    )

    def fake_run(cmd: list[str], *args: Any, **kwargs: Any) -> Any:
        return _fake_completed(returncode=0, stdout="", stderr="")

    with patch.object(subprocess, "run", side_effect=fake_run):
        rocmfp4.stage(fork)

    updated = json.loads(backend_versions.read_text(encoding="utf-8"))
    assert updated["llamacpp-rocmfp4"]["rocm"] == "b1300"
    # Other fields untouched.
    assert updated["llamacpp"]["vulkan"] == "b9632"


# ----------------------------------------------------------------------
# Cycle 4: bump commit message + identity.
# ----------------------------------------------------------------------


def test_rocmfp4_stage_run_authors_bump_commit(tmp_path: Path) -> None:
    """A successful staging authors a ``chore(rocmfp4): bump to <version>`` commit."""
    fork = tmp_path / "fork"
    fork.mkdir()
    # Initialise as a real git repo so ``git commit`` can run.
    subprocess.run(
        ["git", "init", "--quiet", "--initial-branch=main"],
        cwd=fork,
        check=True,
        capture_output=True,
    )
    subprocess.run(
        ["git", "config", "user.email", "fixture@example.com"],
        cwd=fork,
        check=True,
        capture_output=True,
    )
    subprocess.run(
        ["git", "config", "user.name", "Fixture"],
        cwd=fork,
        check=True,
        capture_output=True,
    )
    contrib = fork / "contrib" / "rocmfp4"
    contrib.mkdir(parents=True)
    (contrib / "version.txt").write_text("b1301\n", encoding="utf-8")
    resources = fork / "src" / "cpp" / "resources"
    resources.mkdir(parents=True)
    backend_versions = resources / "backend_versions.json"
    backend_versions.write_text(
        json.dumps({"llamacpp-rocmfp4": {"rocm": "b1293"}}) + "\n",
        encoding="utf-8",
    )

    commit_calls: list[list[str]] = []
    real_run = subprocess.run

    def fake_run(cmd: list[str], *args: Any, **kwargs: Any) -> Any:
        if cmd[:1] == ["bash"] and "build-and-stage.sh" in cmd[1]:
            return _fake_completed(returncode=0)
        if "commit" in cmd:
            commit_calls.append(cmd)
            return _fake_completed(returncode=0, stdout="", stderr="")
        if "add" in cmd:
            return _fake_completed(returncode=0)
        if "clean" in cmd:
            return _fake_completed(returncode=0, stdout="", stderr="")
        return cast(Any, real_run(cmd, *args, **kwargs))

    with patch.object(subprocess, "run", side_effect=fake_run):
        rocmfp4.stage(fork, rocmfp4_upstream_sha="abc1234deadbeef")

    assert commit_calls, "git commit was never invoked"
    commit_cmd = commit_calls[0]
    # Subject line is the chore commit message.
    assert "-m" in commit_cmd
    msg_idx = commit_cmd.index("-m")
    assert commit_cmd[msg_idx + 1] == "chore(rocmfp4): bump to b1301"
    # Body includes the rocmfp4 upstream SHA.
    assert commit_cmd[msg_idx + 2] == "-m"
    assert "abc1234deadbeef" in commit_cmd[msg_idx + 3]
    # Agent identity is set via -c env-equivalent flags.
    assert "-c" in commit_cmd and "user.name=lemonade-updater" in commit_cmd
    assert "-c" in commit_cmd and "user.email=lemonade-updater@localhost" in commit_cmd


def test_rocmfp4_stage_run_treats_nothing_to_commit_as_success(
    tmp_path: Path,
) -> None:
    """Regression: when the staged version already matches HEAD, git commit
    exits non-zero with "nothing to commit". The orchestrator must treat
    this as a successful no-op bump (committed=False), not a preflight
    failure.
    """
    fork = tmp_path / "fork"
    fork.mkdir()
    subprocess.run(
        ["git", "init", "--quiet", "--initial-branch=main"],
        cwd=fork,
        check=True,
        capture_output=True,
    )
    subprocess.run(
        ["git", "config", "user.email", "fixture@example.com"],
        cwd=fork,
        check=True,
        capture_output=True,
    )
    subprocess.run(
        ["git", "config", "user.name", "Fixture"],
        cwd=fork,
        check=True,
        capture_output=True,
    )

    contrib = fork / "contrib" / "rocmfp4"
    contrib.mkdir(parents=True)
    (contrib / "version.txt").write_text("b1293\n", encoding="utf-8")
    resources = fork / "src" / "cpp" / "resources"
    resources.mkdir(parents=True)
    backend_versions = resources / "backend_versions.json"
    backend_versions.write_text(
        '{"llamacpp-rocmfp4": {"rocm": "b1293"}}\n', encoding="utf-8"
    )
    subprocess.run(
        ["git", "add", "-A"], cwd=fork, check=True, capture_output=True
    )
    subprocess.run(
        ["git", "commit", "--quiet", "-m", "initial"],
        cwd=fork,
        check=True,
        capture_output=True,
    )

    def fake_run(cmd: list[str], *args: Any, **kwargs: Any) -> Any:
        # Build-and-stage shell invocation: succeeds, so contrib/rocmfp4
        # is populated (but in this test it's already on disk).
        if cmd[0] == "bash":
            return _fake_completed(returncode=0)
        # git clean of untracked files in contrib/rocmfp4: succeeds.
        if cmd[:2] == ["git", "clean"]:
            return _fake_completed(returncode=0)
        # git add of backend_versions.json: succeeds (no-op add).
        if cmd[:2] == ["git", "-c"] and "add" in cmd:
            return _fake_completed(returncode=0)
        # git commit of the bump: real git exits 1 with "nothing to
        # commit" when the staged value already matches HEAD.
        if cmd[:2] == ["git", "-c"] and "commit" in cmd:
            return _fake_completed(
                returncode=1,
                stdout="",
                stderr="On branch rocmfp4\nnothing to commit, working tree clean\n",
            )
        return _fake_completed(returncode=0)

    with patch.object(subprocess, "run", side_effect=fake_run):
        result = rocmfp4.stage(fork, rocmfp4_upstream_sha="abc1234")

    assert result.success is True
    assert result.committed is False
    assert result.version == "b1293"
    assert result.rocmfp4_sha == "abc1234"


def test_rocmfp4_stage_run_cleans_untracked_contrib_files(
    tmp_path: Path,
) -> None:
    """Regression: ROCm runtime libs generate files in contrib/rocmfp4/rocm-libs/
    on first load (.hipInfo, cmake/, etc.). Without ``git clean``, the
    subsequent ``git commit`` exits 1 with "nothing added to commit but
    untracked files present" -- falsely triggering preflight failure.
    """
    fork = tmp_path / "fork"
    fork.mkdir()
    subprocess.run(
        ["git", "init", "--quiet", "--initial-branch=main"],
        cwd=fork,
        check=True,
        capture_output=True,
    )
    subprocess.run(
        ["git", "config", "user.email", "fixture@example.com"],
        cwd=fork,
        check=True,
        capture_output=True,
    )
    subprocess.run(
        ["git", "config", "user.name", "Fixture"],
        cwd=fork,
        check=True,
        capture_output=True,
    )

    contrib = fork / "contrib" / "rocmfp4"
    contrib.mkdir(parents=True)
    (contrib / "version.txt").write_text("b1301\n", encoding="utf-8")
    resources = fork / "src" / "cpp" / "resources"
    resources.mkdir(parents=True)
    backend_versions = resources / "backend_versions.json"
    backend_versions.write_text(
        json.dumps({"llamacpp-rocmfp4": {"rocm": "b1293"}}) + "\n",
        encoding="utf-8",
    )

    calls: list[list[str]] = []

    def fake_run(cmd: list[str], *args: Any, **kwargs: Any) -> Any:
        calls.append(cmd)
        if cmd[0] == "bash":
            return _fake_completed(returncode=0)
        if "clean" in cmd:
            return _fake_completed(returncode=0, stdout="", stderr="")
        if "add" in cmd:
            return _fake_completed(returncode=0)
        if "commit" in cmd:
            return _fake_completed(returncode=0, stdout="", stderr="")
        return _fake_completed(returncode=0)

    with patch.object(subprocess, "run", side_effect=fake_run):
        rocmfp4.stage(fork, rocmfp4_upstream_sha="abc1234")

    clean_calls = [c for c in calls if c[:2] == ["git", "clean"]]
    assert clean_calls, f"expected git clean, got {calls}"
    assert "contrib/rocmfp4" in clean_calls[0]


def test_rocmfp4_stage_run_treats_nothing_added_to_commit_as_success(
    tmp_path: Path,
) -> None:
    """Regression: when ``git clean`` is somehow skipped or untracked
    files reappear, ``git commit`` may exit 1 with "nothing added to
    commit but untracked files present". Treat this as a successful
    no-op, same as the cleaner "nothing to commit" message.
    """
    fork = tmp_path / "fork"
    fork.mkdir()
    subprocess.run(
        ["git", "init", "--quiet", "--initial-branch=main"],
        cwd=fork,
        check=True,
        capture_output=True,
    )
    subprocess.run(
        ["git", "config", "user.email", "fixture@example.com"],
        cwd=fork,
        check=True,
        capture_output=True,
    )
    subprocess.run(
        ["git", "config", "user.name", "Fixture"],
        cwd=fork,
        check=True,
        capture_output=True,
    )

    contrib = fork / "contrib" / "rocmfp4"
    contrib.mkdir(parents=True)
    (contrib / "version.txt").write_text("b1293\n", encoding="utf-8")
    resources = fork / "src" / "cpp" / "resources"
    resources.mkdir(parents=True)
    backend_versions = resources / "backend_versions.json"
    backend_versions.write_text(
        '{"llamacpp-rocmfp4": {"rocm": "b1293"}}\n', encoding="utf-8"
    )
    subprocess.run(
        ["git", "add", "-A"], cwd=fork, check=True, capture_output=True
    )
    subprocess.run(
        ["git", "commit", "--quiet", "-m", "initial"],
        cwd=fork,
        check=True,
        capture_output=True,
    )

    def fake_run(cmd: list[str], *args: Any, **kwargs: Any) -> Any:
        if cmd[0] == "bash":
            return _fake_completed(returncode=0)
        if cmd[:2] == ["git", "clean"]:
            return _fake_completed(returncode=0)
        if cmd[:2] == ["git", "-c"] and "add" in cmd:
            return _fake_completed(returncode=0)
        if cmd[:2] == ["git", "-c"] and "commit" in cmd:
            return _fake_completed(
                returncode=1,
                stdout=(
                    "On branch rocmfp4\n"
                    "Untracked files:\n"
                    "  contrib/rocmfp4/rocm-libs/.hipInfo\n"
                    "nothing added to commit but untracked files present\n"
                ),
                stderr="",
            )
        return _fake_completed(returncode=0)

    with patch.object(subprocess, "run", side_effect=fake_run):
        result = rocmfp4.stage(fork, rocmfp4_upstream_sha="abc1234")

    assert result.success is True
    assert result.committed is False
    assert result.version == "b1293"


def test_fetch_upstream_sha_parses_ls_remote_output() -> None:
    """Regression: ``fetch_upstream_sha`` parses the standard
    ``<sha>\\trefs/heads/<branch>`` output of ``git ls-remote``.
    """
    fake_stdout = (
        "abc1234deadbeef\trefs/heads/mtp-rocmfp4-strix\n"
        "ffff0000\trefs/heads/other-branch\n"
    )

    def fake_run(cmd: list[str], *args: Any, **kwargs: Any) -> Any:
        return _fake_completed(returncode=0, stdout=fake_stdout, stderr="")

    with patch.object(subprocess, "run", side_effect=fake_run):
        sha = rocmfp4.fetch_upstream_sha()

    assert sha == "abc1234deadbeef"


def test_fetch_upstream_sha_returns_none_on_error() -> None:
    """Regression: ``fetch_upstream_sha`` returns ``None`` and emits a
    warning when ``git ls-remote`` fails (e.g. network error). The
    orchestrator then falls back to ``"(unknown)"`` rather than
    failing the whole Run.
    """
    def fake_run(cmd: list[str], *args: Any, **kwargs: Any) -> Any:
        return _fake_completed(returncode=128, stdout="", stderr="fatal: unable to access")

    with patch.object(subprocess, "run", side_effect=fake_run):
        sha = rocmfp4.fetch_upstream_sha()

    assert sha is None


# ----------------------------------------------------------------------
# Cycle 5: preflight failure path.
# ----------------------------------------------------------------------


def test_rocmfp4_stage_run_clears_contrib_on_failure(tmp_path: Path) -> None:
    """On staging failure, ``contrib/rocmfp4/*`` is removed and success=False."""
    fork = tmp_path / "fork"
    fork.mkdir()
    contrib = fork / "contrib" / "rocmfp4"
    contrib.mkdir(parents=True)
    (contrib / "version.txt").write_text("stale\n", encoding="utf-8")
    (contrib / "llama-rocmfp4-server").write_text("binary\n", encoding="utf-8")

    def fake_run(cmd: list[str], *args: Any, **kwargs: Any) -> Any:
        # Simulate a build failure.
        return _fake_completed(returncode=1, stderr="build failed")

    with patch.object(subprocess, "run", side_effect=fake_run):
        result = rocmfp4.stage(fork)

    assert result.success is False
    # Contrib is cleared.
    assert not (contrib / "version.txt").exists()
    assert not (contrib / "llama-rocmfp4-server").exists()
    assert contrib.exists()  # the directory itself remains


def test_rocmfp4_stage_failure_restores_tracked_contrib_files(
    tmp_path: Path,
) -> None:
    """Regression: preflight failure must restore tracked files in contrib/rocmfp4.

    The upstream build-and-stage.sh does ``rm -rf "$CONTRIB"/*`` before
    staging. If the script fails between that rm and the staging writes,
    ``contrib/rocmfp4/`` is left empty -- and if those files were tracked
    in git, the next rebase aborts with "You have unstaged changes."

    The orchestrator therefore runs ``git checkout HEAD -- contrib/rocmfp4/``
    after clearing, so the index matches HEAD and the next rebase can proceed.
    """
    fork = tmp_path / "fork"
    fork.mkdir()
    subprocess.run(
        ["git", "init", "--quiet", "--initial-branch=main"],
        cwd=fork,
        check=True,
        capture_output=True,
    )
    subprocess.run(
        ["git", "config", "user.email", "fixture@example.com"],
        cwd=fork,
        check=True,
        capture_output=True,
    )
    subprocess.run(
        ["git", "config", "user.name", "fixture"],
        cwd=fork,
        check=True,
        capture_output=True,
    )

    contrib = fork / "contrib" / "rocmfp4"
    contrib.mkdir(parents=True)
    (contrib / "version.txt").write_text("b1293\n", encoding="utf-8")
    (contrib / "llama-rocmfp4-server").write_text("staged-binary\n", encoding="utf-8")
    subprocess.run(
        ["git", "add", "-A"], cwd=fork, check=True, capture_output=True
    )
    subprocess.run(
        ["git", "commit", "--quiet", "-m", "initial"],
        cwd=fork,
        check=True,
        capture_output=True,
    )

    # Simulate the build script's overwrite-then-fail pattern: the file is
    # already gone from the working tree (because _clear_contrib ran first),
    # but the index still has the committed version.
    (contrib / "version.txt").unlink()

    calls: list[list[str]] = []

    def fake_run(cmd: list[str], *args: Any, **kwargs: Any) -> Any:
        calls.append(cmd)
        if cmd[:2] == ["git", "checkout"]:
            return _fake_completed(returncode=0)
        return _fake_completed(returncode=1, stderr="build failed")

    with patch.object(subprocess, "run", side_effect=fake_run):
        result = rocmfp4.stage(fork)

    assert result.success is False
    # The restore step ran against contrib/rocmfp4.
    restore_calls = [
        c for c in calls if c[:2] == ["git", "checkout"] and "contrib/rocmfp4" in c
    ]
    assert restore_calls, f"expected git checkout to restore contrib/rocmfp4, got {calls}"
    assert restore_calls[0] == [
        "git",
        "checkout",
        "HEAD",
        "--",
        "contrib/rocmfp4",
    ]


# ----------------------------------------------------------------------
# Cycle 6: orchestrator wires step in between resolve and Gate A.
# ----------------------------------------------------------------------


def _make_bare_upstream(tmp_path: Path) -> Path:
    bare = tmp_path / "upstream.git"
    bare.mkdir()
    subprocess.run(
        ["git", "init", "--quiet", "--bare", "--initial-branch=main"],
        cwd=bare,
        check=True,
        capture_output=True,
    )
    return bare


def _seed_upstream(bare: Path, files: dict[str, str]) -> str:
    work = bare.parent / "_upstream_work"
    work.mkdir(exist_ok=True)
    subprocess.run(
        ["git", "init", "--quiet", "--initial-branch=main"],
        cwd=work,
        check=True,
        capture_output=True,
    )
    subprocess.run(
        ["git", "config", "user.email", "fixture@example.com"],
        cwd=work,
        check=True,
        capture_output=True,
    )
    subprocess.run(
        ["git", "config", "user.name", "Fixture"],
        cwd=work,
        check=True,
        capture_output=True,
    )
    subprocess.run(
        ["git", "remote", "add", "origin", str(bare)],
        cwd=work,
        check=True,
        capture_output=True,
    )
    for name, content in files.items():
        (work / name).write_text(content, encoding="utf-8")
    subprocess.run(["git", "add", "-A"], cwd=work, check=True, capture_output=True)
    subprocess.run(
        ["git", "commit", "--quiet", "-m", "initial upstream"],
        cwd=work,
        check=True,
        capture_output=True,
    )
    subprocess.run(
        ["git", "push", "--quiet", "origin", "main"],
        cwd=work,
        check=True,
        capture_output=True,
    )
    return subprocess.run(
        ["git", "rev-parse", "HEAD"],
        cwd=work,
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()


def _make_fork(tmp_path: Path, bare: Path, branch: str = "lemonade-fork") -> Path:
    fork = tmp_path / "fork"
    subprocess.run(
        ["git", "clone", "--quiet", str(bare), str(fork)],
        cwd=tmp_path,
        check=True,
        capture_output=True,
    )
    subprocess.run(
        ["git", "config", "user.email", "fixture@example.com"],
        cwd=fork,
        check=True,
        capture_output=True,
    )
    subprocess.run(
        ["git", "config", "user.name", "Fork"],
        cwd=fork,
        check=True,
        capture_output=True,
    )
    subprocess.run(
        ["git", "checkout", "--quiet", "-b", branch],
        cwd=fork,
        check=True,
        capture_output=True,
    )
    return fork


def _write_config(
    tmp_path: Path,
    *,
    repo_path: Path,
    branch: str = "lemonade-fork",
    db_path: Path,
) -> Path:
    cfg = tmp_path / "config.ini"
    cfg.write_text(
        "[lemonade.repo]\n"
        f"path = {repo_path}\n"
        "[lemonade.rebase]\n"
        f"branch = {branch}\n"
        "[rocmfp4]\n"
        "enabled = true\n",
        encoding="utf-8",
    )
    return cfg


def test_run_workflow_invokes_rocmfp4_stage_between_resolve_and_gate_a(
    tmp_path: Path,
) -> None:
    """``run_workflow`` calls ``rocmfp4_stage`` between resolve and Gate A.

    Verified by call order: ``start_rebase`` -> ``rocmfp4_stage`` ->
    ``host_build`` (and the rocmfp4 stage runs even when there are no
    conflicts, because the spec says "always runs when configured").
    """
    from click.testing import CliRunner

    from lemonade_updater.cli import main

    bare = _make_bare_upstream(tmp_path)
    _seed_upstream(bare, {"README.md": "hi\n"})
    fork = _make_fork(tmp_path, bare)
    db_path = tmp_path / "state.db"
    cfg = _write_config(tmp_path, repo_path=fork, db_path=db_path)

    # Stage a fake version.txt and backend_versions.json so the staging
    # step sees a real result.
    contrib = fork / "contrib" / "rocmfp4"
    contrib.mkdir(parents=True)
    (contrib / "version.txt").write_text("b1302\n", encoding="utf-8")
    resources = fork / "src" / "cpp" / "resources"
    resources.mkdir(parents=True)
    (resources / "backend_versions.json").write_text(
        json.dumps({"llamacpp-rocmfp4": {"rocm": "b1293"}}) + "\n",
        encoding="utf-8",
    )

    call_order: list[str] = []
    real_run = subprocess.run

    def tracking_run(cmd: list[str], *args: Any, **kwargs: Any) -> Any:
        if cmd[:1] == ["bash"] and "build-and-stage.sh" in cmd[1]:
            call_order.append("rocmfp4_stage")
            return _fake_completed(returncode=0)
        if cmd[:1] == ["cmake"]:
            call_order.append("host_build")
            return _fake_completed(returncode=0)
        if cmd[:1] == ["docker"] and cmd[1] == "build":
            call_order.append("docker_build")
            return _fake_completed(returncode=0)
        if cmd[:1] == ["docker"] and cmd[1] == "run":
            return _fake_completed(returncode=0, stdout="lemond --help\n", stderr="")
        if cmd[:1] == ["docker"] and cmd[1] == "inspect":
            return _fake_completed(returncode=0, stdout="sha256:deadbeefcafe\n", stderr="")
        if cmd[:1] == ["docker"] and cmd[1] == "tag":
            return _fake_completed(returncode=0)
        if cmd[:1] == ["docker"] and cmd[1] == "images":
            return _fake_completed(returncode=0, stdout="lemonade:prev0000", stderr="")
        if cmd[:1] == ["docker"] and cmd[1] == "rmi":
            return _fake_completed(returncode=0)
        if cmd[:1] == ["docker"] and cmd[1] == "compose":
            return _fake_completed(returncode=0)
        if cmd[:1] == ["git"] and cmd[1] == "rebase":
            call_order.append("rebase")
            return _fake_completed(returncode=0, stdout="", stderr="")
        if cmd[:1] == ["git"] and "commit" in cmd:
            return _fake_completed(returncode=0)
        if cmd[:1] == ["git"] and "add" in cmd and "--" in cmd:
            return _fake_completed(returncode=0)
        return cast(Any, real_run(cmd, *args, **kwargs))

    runner = CliRunner()
    # Patch the host_build symbol the orchestrator imported into its
    # namespace so the synthetic-success path still records into
    # call_order.
    from lemonade_updater import workflow as _workflow

    real_host_build = _workflow.host_build

    def tracking_host_build(repo_path: Path) -> Any:
        call_order.append("host_build")
        return real_host_build(repo_path)

    with (
        patch.object(subprocess, "run", side_effect=tracking_run),
        patch.object(_workflow, "host_build", side_effect=tracking_host_build),
    ):
        result = runner.invoke(
            main,
            ["--config", str(cfg), "run"],
            env={"LEMONADE_UPDATER_DB": str(db_path)},
        )

    assert result.exit_code == 0, (
        f"workflow run failed (exit {result.exit_code}):\n"
        f"STDOUT:\n{result.output}\nEXC: {result.exception!r}"
    )
    # The rocmfp4 staging must happen between rebase and host_build.
    assert "rocmfp4_stage" in call_order, f"rocmfp4_stage missing from {call_order}"
    rebase_idx = call_order.index("rebase")
    rocmfp4_idx = call_order.index("rocmfp4_stage")
    host_build_idx = call_order.index("host_build")
    assert rebase_idx < rocmfp4_idx < host_build_idx, (
        f"call order wrong: rebase={rebase_idx}, "
        f"rocmfp4_stage={rocmfp4_idx}, host_build={host_build_idx}; "
        f"all={call_order}"
    )


# ----------------------------------------------------------------------
# Cycle 7: resolver _SYSTEM_PROMPT contains the targeted addition.
# ----------------------------------------------------------------------


def test_system_prompt_mentions_backend_versions_json_and_contrib_rocmfp4() -> None:
    """The resolver system prompt carries the targeted addition for the two paths."""
    from lemonade_updater.resolver.prompt import _SYSTEM_PROMPT

    assert "backend_versions.json" in _SYSTEM_PROMPT
    assert "contrib/rocmfp4/" in _SYSTEM_PROMPT


# ----------------------------------------------------------------------
# Cycle 8: Gate A failure still fires Rollback (regression).
# ----------------------------------------------------------------------


def test_gate_a_failure_preserves_branch_and_records_state(tmp_path: Path) -> None:
    """Existing Gate A failure path still works after slice 018 wiring (regression).

    The rocmfp4 staging step is a NEW preflight step. It must NOT
    interfere with the proven Gate A failure contract: a Gate A failure
    must still exit 1 with ``failure_stage='gate_a'`` recorded, and the
    rebase must be aborted (so the LLM-resolved branch state from the
    PRECEDING cycle is preserved, exactly as before slice 018).
    """
    from click.testing import CliRunner

    from lemonade_updater.cli import main

    bare = _make_bare_upstream(tmp_path)
    _seed_upstream(bare, {"README.md": "hi\n"})
    fork = _make_fork(tmp_path, bare)

    # Advance upstream so the run actually exercises Gate A.
    work = bare.parent / "_upstream_work"
    (work / "CHANGELOG.md").write_text("changelog\n", encoding="utf-8")
    subprocess.run(["git", "add", "-A"], cwd=work, check=True, capture_output=True)
    subprocess.run(
        ["git", "commit", "--quiet", "-m", "upstream: changelog"],
        cwd=work,
        check=True,
        capture_output=True,
    )
    subprocess.run(
        ["git", "push", "--quiet", "origin", "main"],
        cwd=work,
        check=True,
        capture_output=True,
    )

    # Stage a fake rocmfp4 directory so the preflight step succeeds.
    contrib = fork / "contrib" / "rocmfp4"
    contrib.mkdir(parents=True)
    (contrib / "version.txt").write_text("b1303\n", encoding="utf-8")
    resources = fork / "src" / "cpp" / "resources"
    resources.mkdir(parents=True)
    (resources / "backend_versions.json").write_text(
        json.dumps({"llamacpp-rocmfp4": {"rocm": "b1293"}}) + "\n",
        encoding="utf-8",
    )

    # Create a build/ directory so host_build() actually invokes
    # ``cmake --build build`` (otherwise it short-circuits to
    # synthetic success and Gate A never fails).
    (fork / "build").mkdir(parents=True)

    db_path = tmp_path / "state.db"
    cfg = _write_config(tmp_path, repo_path=fork, db_path=db_path)

    abort_called: list[bool] = []
    real_run = subprocess.run

    def fake_run(cmd: list[str], *args: Any, **kwargs: Any) -> Any:
        with open("/tmp/fake_run.log", "a") as f:
            f.write(f"GOT CMD: {cmd}\n")
        if cmd[:1] == ["bash"] and "build-and-stage.sh" in cmd[1]:
            return _fake_completed(returncode=0)
        if cmd[:1] == ["cmake"]:
            # Gate A fails.
            return _fake_completed(returncode=1, stderr="cmake failed")
        if cmd[:1] == ["git"] and cmd[1] == "rebase" and "--abort" in cmd:
            abort_called.append(True)
            return _fake_completed(returncode=0)
        if cmd[:1] == ["git"] and "commit" in cmd:
            return _fake_completed(returncode=0)
        return cast(Any, real_run(cmd, *args, **kwargs))

    runner = CliRunner()
    with patch("subprocess.run", side_effect=fake_run):
        result = runner.invoke(
            main,
            ["--config", str(cfg), "run"],
            env={"LEMONADE_UPDATER_DB": str(db_path)},
        )

    assert result.exit_code == 1, (
        f"gate_a failure should exit 1; got {result.exit_code}: {result.output}"
    )
    assert abort_called, "abort_rebase was not called on Gate A failure"
    with sqlite3.connect(db_path) as conn:
        row = conn.execute(
            "SELECT outcome, failure_stage, rocmfp4_sha_after FROM runs "
            "ORDER BY id DESC LIMIT 1"
        ).fetchone()
    outcome, failure_stage, rocmfp4_after = row
    assert outcome == "failed"
    assert failure_stage == "gate_a"
    # The rocmfp4 staging succeeded BEFORE Gate A. The sha_after is
    # populated from the staging result. This proves the orchestrator
    # did not skip the staging step when Gate A fails (i.e. the
    # preflight step ran and was successful).
    assert rocmfp4_after is not None, "rocmfp4_sha_after should be set after successful staging"
