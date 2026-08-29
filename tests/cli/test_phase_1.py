"""End-to-end Phase 1 rebase loop tests (slice 008).

These tests drive the full ``lemonade-updater run`` workflow:

  1. ``fetch_upstream`` (slice 6)
  2. ``capture_backup`` (slice 5)
  3. ``start_rebase`` (slice 6) — clean rebase skips the resolver
  4. Gate A host build (slice 008)
  5. ``record_run`` row in state.db

The tests use a fake bare upstream + a fork clone in ``tmp_path``; no
network access. LLM calls are mocked so the suite doesn't depend on a
real provider. The host build (cmake) is mocked via subprocess.run
because cmake is not guaranteed on the test runner.
"""

from __future__ import annotations

import json
import sqlite3
import subprocess
from pathlib import Path
from typing import Any, cast
from unittest.mock import patch

from click.testing import CliRunner

from lemonade_updater.cli import main

# ----------------------------------------------------------------------
# Helpers
# ----------------------------------------------------------------------


def _run_git(cwd: Path, *args: str, check: bool = True) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", *args],
        cwd=cwd,
        capture_output=True,
        text=True,
        check=check,
    )


# Type alias for subprocess.run mocks. All our test mocks return a real
# ``CompletedProcess[str]`` (via ``_fake_completed``).
_SubprocessResult = subprocess.CompletedProcess[str]


def _make_bare_upstream(tmp_path: Path) -> Path:
    """Empty bare git repo to serve as a fake 'origin'."""
    bare = tmp_path / "upstream.git"
    bare.mkdir()
    _run_git(bare, "init", "--quiet", "--bare", "--initial-branch=main")
    return bare


def _seed_upstream(bare: Path, files: dict[str, str]) -> str:
    """Create a working tree, commit ``files``, push to ``bare``. Return SHA."""
    work = bare.parent / "_upstream_work"
    work.mkdir(exist_ok=True)
    _run_git(work, "init", "--quiet", "--initial-branch=main")
    _run_git(work, "config", "user.email", "fixture@example.com")
    _run_git(work, "config", "user.name", "Fixture")
    _run_git(work, "remote", "add", "origin", str(bare))
    for name, content in files.items():
        (work / name).write_text(content, encoding="utf-8")
    _run_git(work, "add", "-A")
    _run_git(work, "commit", "--quiet", "-m", "initial upstream")
    _run_git(work, "push", "--quiet", "origin", "main")
    return _run_git(work, "rev-parse", "HEAD").stdout.strip()


def _make_fork(tmp_path: Path, bare: Path, branch: str = "lemonade-fork") -> Path:
    """Clone ``bare`` into tmp_path/fork, create ``branch`` at origin/main."""
    fork = tmp_path / "fork"
    _run_git(tmp_path, "clone", "--quiet", str(bare), str(fork))
    _run_git(fork, "config", "user.email", "fixture@example.com")
    _run_git(fork, "config", "user.name", "Fork")
    _run_git(fork, "checkout", "--quiet", "-b", branch)
    return fork


def _write_config(
    tmp_path: Path,
    *,
    repo_path: Path,
    branch: str = "lemonade-fork",
    db_path: Path,
) -> Path:
    """Write a config.ini pointing at the given fork + db path."""
    cfg = tmp_path / "config.ini"
    cfg.write_text(
        f"[lemonade.repo]\npath = {repo_path}\n[lemonade.rebase]\nbranch = {branch}\n",
        encoding="utf-8",
    )
    return cfg


def _jsonl_events(stdout: str) -> list[dict[str, object]]:
    """Parse stdout as one JSON object per line, ignoring blanks."""
    events: list[dict[str, object]] = []
    for line in stdout.splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            events.append(json.loads(line))
        except json.JSONDecodeError:
            continue
    return events


def _text_resolution_response(text: str) -> dict[str, Any]:
    """A litellm-shaped response that emits only text (no tool calls)."""
    return {
        "choices": [
            {
                "index": 0,
                "message": {
                    "role": "assistant",
                    "content": text,
                },
                "finish_reason": "stop",
            }
        ]
    }


def _fake_completed(
    returncode: int = 0, stdout: str = "", stderr: str = ""
) -> subprocess.CompletedProcess[str]:
    """Return a real ``CompletedProcess[str]`` for test mocks."""
    return subprocess.CompletedProcess(args=[], returncode=returncode, stdout=stdout, stderr=stderr)


# Snapshot the real subprocess.run at import time. Patches in the
# tests below use ``patch("subprocess.run", ...)`` which replaces
# ``subprocess.run`` module-wide; the helpers below reach for this
# snapshot to call through the unpatched implementation.
_real_subprocess_run = subprocess.run


def _passthrough_subprocess(cmd: list[str], *args: Any, **kwargs: Any) -> _SubprocessResult:
    """Run git for real, mock cmake + docker (non-gated test suite).

    Captures the real ``subprocess.run`` at import time so the
    passthrough does not recurse into itself when ``subprocess.run``
    is patched globally in tests.

    Mocks:
    - ``cmake`` -> exit 0 (Gate A is "skipped" on no build dir, but if
      a build dir exists we still want this passthrough to work).
    - ``docker build`` -> exit 0, the image "exists" with a fake SHA.
    - ``docker inspect lemonade:current`` -> returns the fake SHA.
    - ``docker tag`` -> exit 0 (re-tag is a no-op for the test).
    - ``docker images`` -> empty (nothing to prune).
    """
    if cmd[:1] == ["cmake"]:
        return _fake_completed(returncode=0, stdout="cmake ok\n", stderr="")
    if cmd[:1] == ["docker"]:
        # Slice 009: docker-build / binary-sanity / image-tagging.
        if cmd[1] == "build":
            return _fake_completed(
                returncode=0,
                stdout="mocking docker build\n",
                stderr="",
            )
        if cmd[1] == "compose":
            return _fake_completed(returncode=0)
        if cmd[1] == "run":
            # `docker run --rm <image> lemond --help` for binary_sanity.
            return _fake_completed(returncode=0, stdout="lemond --help\n", stderr="")
        if cmd[1] == "inspect":
            # Return the versioned-tag SHA we used so current_image_sha
            # resolves to a stable string.
            return _fake_completed(
                returncode=0,
                stdout="sha256:deadbeefcafe\n",
                stderr="",
            )
        if cmd[1] == "tag":
            return _fake_completed(returncode=0)
        if cmd[1] == "images":
            return _fake_completed(returncode=0, stdout="")
        if cmd[1] == "rmi":
            return _fake_completed(returncode=0)
        # Unknown docker subcommand: fail loudly so test bugs surface.
        return _fake_completed(returncode=1, stderr=f"unexpected docker cmd: {cmd}")
    # Pass through to real subprocess.run (not the patched name).
    return cast(_SubprocessResult, _real_subprocess_run(cmd, *args, **kwargs))  # noqa: S603 -- test passthrough


# ----------------------------------------------------------------------
# Tests
# ----------------------------------------------------------------------


def test_clean_rebase_exits_0(tmp_path: Path) -> None:
    """Clean rebase (no conflicts) on upstream advance -> exit 0 + state.db row.

    Acceptance criterion: ``run`` against a no-conflict fixture exits 0
    and writes a successful state.db row.
    """
    bare = _make_bare_upstream(tmp_path)
    _seed_upstream(bare, {"README.md": "hi\n"})
    fork = _make_fork(tmp_path, bare)

    # Advance upstream: add a new file the fork does NOT touch.
    work = bare.parent / "_upstream_work"
    (work / "CHANGELOG.md").write_text("changelog\n", encoding="utf-8")
    _run_git(work, "add", "-A")
    _run_git(work, "commit", "--quiet", "-m", "upstream: changelog")
    _run_git(work, "push", "--quiet", "origin", "main")

    db_path = tmp_path / "state.db"
    cfg = _write_config(tmp_path, repo_path=fork, db_path=db_path)

    runner = CliRunner()
    with patch("subprocess.run", side_effect=_passthrough_subprocess):
        result = runner.invoke(
            main,
            ["--config", str(cfg), "run"],
            env={"LEMONADE_UPDATER_DB": str(db_path)},
        )

    assert result.exit_code == 0, (
        f"run failed (exit {result.exit_code}):\n"
        f"STDOUT:\n{result.output}\nEXC:\n{result.exception!r}"
    )

    # A row was written with outcome=success.
    with sqlite3.connect(db_path) as conn:
        rows = conn.execute(
            "SELECT outcome, failure_stage, upstream_sha_after, image_sha_after "
            "FROM runs ORDER BY id ASC"
        ).fetchall()
    assert len(rows) == 1
    outcome, failure_stage, upstream_after, image_sha_after = rows[0]
    assert outcome == "success"
    assert failure_stage is None
    assert upstream_after  # recorded
    # Slice 009: Gate B ran and tagged lemonade:current; image_sha_after
    # recorded on the row.
    assert image_sha_after == "sha256:deadbeefcafe", (
        f"image_sha_after should be the mock docker Id; got {image_sha_after!r}"
    )

    # Events emitted in order: fetch_upstream, capture_backup, start_rebase,
    # host_build, record_run, executed.
    events = _jsonl_events(result.output)
    event_names = [e["event"] for e in events]
    assert "fetch_upstream" in event_names, f"events={event_names}"
    assert "capture_backup" in event_names, f"events={event_names}"
    assert "start_rebase" in event_names, f"events={event_names}"
    assert "host_build" in event_names, f"events={event_names}"
    assert "docker_build" in event_names, f"events={event_names}"
    assert "binary_sanity" in event_names, f"events={event_names}"
    assert "tag_current" in event_names, f"events={event_names}"
    assert "prune_old" in event_names, f"events={event_names}"
    assert "record_run" in event_names, f"events={event_names}"
    assert "executed" in event_names, f"events={event_names}"


def test_resolved_conflict_exits_0(tmp_path: Path) -> None:
    """Planted conflict + mocked LLM returning a valid resolution -> exit 0.

    Acceptance criterion: ``run`` against a planted-conflict fixture
    (with a mocked LLM returning a valid resolution) exits 0 and
    writes a successful state.db row.
    """
    bare = _make_bare_upstream(tmp_path)
    _seed_upstream(bare, {"conflict.txt": "shared\n"})
    fork = _make_fork(tmp_path, bare)

    # Fork-side change on conflict.txt.
    (fork / "conflict.txt").write_text("fork change\n", encoding="utf-8")
    _run_git(fork, "add", "-A")
    _run_git(fork, "commit", "--quiet", "-m", "fork: edit conflict.txt")

    # Upstream-side change on the same file (textual-overlap conflict).
    work = bare.parent / "_upstream_work"
    (work / "conflict.txt").write_text("upstream change\n", encoding="utf-8")
    _run_git(work, "add", "-A")
    _run_git(work, "commit", "--quiet", "-m", "upstream: edit conflict.txt")
    _run_git(work, "push", "--quiet", "origin", "main")

    db_path = tmp_path / "state.db"
    cfg = _write_config(tmp_path, repo_path=fork, db_path=db_path)

    runner = CliRunner()
    # LLM returns a clean resolution directly (no tool calls).
    resolved_text = "resolved: fork + upstream combined\n"
    with patch(
        "litellm.completion",
        return_value=_text_resolution_response(resolved_text),
    ):
        with patch("subprocess.run", side_effect=_passthrough_subprocess):
            result = runner.invoke(
                main,
                ["--config", str(cfg), "run"],
                env={"LEMONADE_UPDATER_DB": str(db_path)},
            )

    assert result.exit_code == 0, (
        f"run failed (exit {result.exit_code}):\n"
        f"STDOUT:\n{result.output}\nEXC:\n{result.exception!r}"
    )

    # State row: success, conflict metrics recorded.
    with sqlite3.connect(db_path) as conn:
        row = conn.execute(
            "SELECT outcome, conflicts_total, conflicts_resolved_by_llm "
            "FROM runs ORDER BY id DESC LIMIT 1"
        ).fetchone()
    outcome, conflicts_total, conflicts_resolved = row
    assert outcome == "success"
    assert conflicts_total == 1
    assert conflicts_resolved == 1

    # The rebase actually completed (no in-progress rebase state).
    rebase_dir = fork / ".git" / "rebase-merge"
    rebase_apply = fork / ".git" / "rebase-apply"
    assert not rebase_dir.exists(), f"rebase-merge dir still present: {rebase_dir}"
    assert not rebase_apply.exists(), f"rebase-apply dir still present: {rebase_apply}"


def test_budget_exhausted_aborts_rebase(tmp_path: Path) -> None:
    """Mocked LLM that always errors -> git rebase --abort called + exit 1.

    Acceptance criterion: ``run`` against a fixture where the LLM
    exceeds budget exits 1, calls ``git rebase --abort``, and writes
    a ``failed`` row with ``failure_stage=resolve``.
    """
    bare = _make_bare_upstream(tmp_path)
    _seed_upstream(bare, {"conflict.txt": "shared\n"})
    fork = _make_fork(tmp_path, bare)

    (fork / "conflict.txt").write_text("fork change\n", encoding="utf-8")
    _run_git(fork, "add", "-A")
    _run_git(fork, "commit", "--quiet", "-m", "fork: edit conflict.txt")

    work = bare.parent / "_upstream_work"
    (work / "conflict.txt").write_text("upstream change\n", encoding="utf-8")
    _run_git(work, "add", "-A")
    _run_git(work, "commit", "--quiet", "-m", "upstream: edit conflict.txt")
    _run_git(work, "push", "--quiet", "origin", "main")

    db_path = tmp_path / "state.db"
    cfg = _write_config(tmp_path, repo_path=fork, db_path=db_path)

    runner = CliRunner()

    # LLM that always emits a tool call — exhausts the per-conflict budget.
    def _always_tool_call(*_a: Any, **_kw: Any) -> dict[str, Any]:
        return {
            "choices": [
                {
                    "index": 0,
                    "message": {
                        "role": "assistant",
                        "tool_calls": [
                            {
                                "id": "call_001",
                                "type": "function",
                                "function": {
                                    "name": "read_file",
                                    "arguments": json.dumps({"path": str(fork / "conflict.txt")}),
                                },
                            }
                        ],
                    },
                    "finish_reason": "tool_calls",
                }
            ]
        }

    # Patch the resolver's ResolutionConfig to use a tiny tool-call
    # budget so the LLM hits the limit quickly. We override the kwargs
    # unconditionally because the orchestrator passes explicit values.
    from lemonade_updater import resolver
    from lemonade_updater.resolver.run import ResolutionConfig

    original_init = ResolutionConfig.__init__

    def _patched_init(self: Any, **kwargs: Any) -> None:  # type: ignore[no-untyped-def]
        kwargs["tool_call_budget"] = 2
        kwargs["max_attempts"] = 1
        original_init(self, **kwargs)

    # Track git invocations so we can assert git rebase --abort was called.
    git_calls: list[list[str]] = []
    real_run = subprocess.run

    def _tracking_run(cmd: list[str], *args: Any, **kwargs: Any) -> _SubprocessResult:
        git_calls.append(list(cmd))
        if cmd[:1] == ["git"]:
            return cast(_SubprocessResult, real_run(cmd, *args, **kwargs))
        # Non-git (e.g. cmake) gets a fake success.
        return _fake_completed()

    with patch("litellm.completion", side_effect=_always_tool_call):
        with patch.object(ResolutionConfig, "__init__", _patched_init):
            with patch("subprocess.run", side_effect=_tracking_run):
                result = runner.invoke(
                    main,
                    ["--config", str(cfg), "run"],
                    env={"LEMONADE_UPDATER_DB": str(db_path)},
                )

    assert result.exit_code == 1, (
        f"run should exit 1 on budget exhaustion, got {result.exit_code}:\n"
        f"STDOUT:\n{result.output}\nEXC:\n{result.exception!r}"
    )

    # git rebase --abort was called.
    assert any(call[:3] == ["git", "rebase", "--abort"] for call in git_calls), (
        f"git rebase --abort was not called; git_calls={git_calls}"
    )

    # State row: failed, failure_stage=resolve.
    with sqlite3.connect(db_path) as conn:
        row = conn.execute(
            "SELECT outcome, failure_stage FROM runs ORDER BY id DESC LIMIT 1"
        ).fetchone()
    outcome, failure_stage = row
    assert outcome == "failed"
    assert failure_stage == "resolve"

    # Silence the unused-import warning for the re-assigned variable.
    _ = resolver


def test_gate_a_failure_aborts_rebase(tmp_path: Path) -> None:
    """Resolved conflict but broken host build -> exit 1.

    Acceptance criterion: ``run`` against a fixture where Gate A fails
    after 2 retries exits 1 and writes a ``failed`` row with
    ``failure_stage=gate_a``.
    """
    bare = _make_bare_upstream(tmp_path)
    _seed_upstream(bare, {"conflict.txt": "shared\n"})
    fork = _make_fork(tmp_path, bare)

    (fork / "conflict.txt").write_text("fork change\n", encoding="utf-8")
    _run_git(fork, "add", "-A")
    _run_git(fork, "commit", "--quiet", "-m", "fork: edit conflict.txt")

    work = bare.parent / "_upstream_work"
    (work / "conflict.txt").write_text("upstream change\n", encoding="utf-8")
    _run_git(work, "add", "-A")
    _run_git(work, "commit", "--quiet", "-m", "upstream: edit conflict.txt")
    _run_git(work, "push", "--quiet", "origin", "main")

    # Create a `build/` directory in the fork so host_build actually
    # runs cmake (rather than short-circuiting because no build dir).
    (fork / "build").mkdir()

    db_path = tmp_path / "state.db"
    cfg = _write_config(tmp_path, repo_path=fork, db_path=db_path)

    runner = CliRunner()

    # LLM resolves the conflict.
    resolved_text = "resolved: combined\n"

    def _failing_build(cmd: list[str], *args: Any, **kwargs: Any) -> _SubprocessResult:
        """Fail cmake, pass through git."""
        if cmd[:1] == ["cmake"]:
            return _fake_completed(returncode=1, stderr="cmake error: undefined reference")
        return cast(_SubprocessResult, _real_subprocess_run(cmd, *args, **kwargs))  # noqa: S603 -- test passthrough

    with patch(
        "litellm.completion",
        return_value=_text_resolution_response(resolved_text),
    ):
        with patch("subprocess.run", side_effect=_failing_build):
            result = runner.invoke(
                main,
                ["--config", str(cfg), "run"],
                env={"LEMONADE_UPDATER_DB": str(db_path)},
            )

    assert result.exit_code == 1, (
        f"run should exit 1 on gate_a failure, got {result.exit_code}:\n"
        f"STDOUT:\n{result.output}\nEXC:\n{result.exception!r}"
    )

    # State row: failed, failure_stage=gate_a.
    with sqlite3.connect(db_path) as conn:
        row = conn.execute(
            "SELECT outcome, failure_stage FROM runs ORDER BY id DESC LIMIT 1"
        ).fetchone()
    outcome, failure_stage = row
    assert outcome == "failed"
    assert failure_stage == "gate_a"
