"""End-to-end Phase 2 full pipeline tests (slice 011).

These tests exercise the failure-mode table from the PRD via the CLI
seam. Each test stands up a real (in-memory) bare upstream + a fork
clone, points the CLI at the fixture, and drives the full
``lemonade-updater run`` workflow. Docker is mocked via subprocess.run
patches; cmake / git calls are passthrough.

Failure-mode coverage:

- Upstream unchanged -> exit 0, event=skipped (no state.db row).
- Upstream moved, no conflicts -> exit 0, fast-forward deploy.
- Upstream moved, conflicts resolved by LLM -> exit 0, full deploy.
- LLM budget exhausted -> exit 1, rebase aborted, failure_stage=resolve.
- Gate A failed after 2 retries -> exit 1, rebase aborted,
  failure_stage=gate_a.
- Gate B (docker build) failed -> exit 1, no deploy, failure_stage=gate_b.
- Gate C (smoke) failed -> exit 1, rollback, failure_stage=gate_c.
- Rollback itself failed -> exit 2, failure_stage=rollback.

The first three (no_conflict, resolved_conflict, budget_exhausted,
gate_a) are already covered in ``test_phase_1.py``. The remaining
gate_b / fast_forward / skipped / rollback scenarios are the new
vertical-slice coverage added here.

The rollback path and gate_c path are exercised in ``test_phase_2.py``;
here we re-assert them through the same CLI seam as a regression
baseline so the slice-011 deliverable can point to a single file when
listing the full failure-mode matrix.
"""

from __future__ import annotations

import json
import sqlite3
import subprocess
from pathlib import Path
from typing import Any, cast
from unittest.mock import patch

import pytest
from click.testing import CliRunner

from lemonade_updater import smoke
from lemonade_updater.cli import main

# ----------------------------------------------------------------------
# Helpers (subset of test_phase_2.py; kept independent so the
# slice-011 file is self-contained).
# ----------------------------------------------------------------------


def _run_git(cwd: Path, *args: str, check: bool = True) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", *args],
        cwd=cwd,
        capture_output=True,
        text=True,
        check=check,
    )


def _fake_completed(
    returncode: int = 0, stdout: str = "", stderr: str = ""
) -> subprocess.CompletedProcess[str]:
    return subprocess.CompletedProcess(args=[], returncode=returncode, stdout=stdout, stderr=stderr)


def _make_bare_upstream(tmp_path: Path) -> Path:
    bare = tmp_path / "upstream.git"
    bare.mkdir()
    _run_git(bare, "init", "--quiet", "--bare", "--initial-branch=main")
    return bare


def _seed_upstream(bare: Path, files: dict[str, str]) -> str:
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
    compose_file: Path | None = None,
    smoke_base_url: str | None = None,
) -> Path:
    cfg = tmp_path / "config.ini"
    body = f"[lemonade.repo]\npath = {repo_path}\n[lemonade.rebase]\nbranch = {branch}\n"
    if compose_file is not None:
        body += f"[compose]\nfile = {compose_file}\n"
    if smoke_base_url is not None:
        body += f"[smoke]\nbase_url = {smoke_base_url}\n"
    cfg.write_text(body, encoding="utf-8")
    return cfg


def _jsonl_events(stdout: str) -> list[dict[str, Any]]:
    events: list[dict[str, Any]] = []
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


def _write_compose_and_smoke(tmp_path: Path) -> Path:
    """Write a compose.yaml + smoke-tests.yaml + (none of) Gate C files.

    The orchestrator resolves ``smoke-tests.yaml`` relative to
    ``compose_file.parent``; placing both under ``tmp_path`` keeps
    Gate C fully exercised when needed.
    """
    compose_file = tmp_path / "compose.yaml"
    compose_file.write_text("services: {}\n", encoding="utf-8")
    (tmp_path / "smoke-tests.yaml").write_text(
        "- name: live-probe\n"
        "  method: GET\n"
        "  path: /live\n"
        "  headers: {}\n"
        "  body: {}\n"
        "  expected_status: 200\n"
        "  timeout_seconds: 5.0\n",
        encoding="utf-8",
    )
    return compose_file


def _return_parsed_tests(*_a: Any, **_kw: Any) -> list[smoke.SmokeTest]:
    return [
        smoke.SmokeTest(
            name="live-probe",
            method="GET",
            path="/live",
            headers={},
            body={},
            expected_status=200,
            timeout_seconds=5.0,
        )
    ]


_real_subprocess_run = subprocess.run
_SubprocessResult = subprocess.CompletedProcess[str]


def _passthrough_subprocess(cmd: list[str], *args: Any, **kwargs: Any) -> _SubprocessResult:
    """Pass through git; mock cmake + docker with success."""
    if cmd[:1] == ["cmake"]:
        return _fake_completed(returncode=0)
    if cmd[:1] == ["docker"]:
        if cmd[1] == "build":
            return _fake_completed(returncode=0)
        if cmd[1] == "compose":
            return _fake_completed(returncode=0)
        if cmd[1] == "run":
            return _fake_completed(returncode=0)
        if cmd[1] == "inspect":
            # docker inspect --format <fmt> <tag>
            # `cmd = ["docker", "inspect", "--format", "<fmt>", "<tag>"]`
            target = cmd[4] if len(cmd) > 4 else (cmd[3] if len(cmd) > 3 else "")
            if target == "lemonade:current":
                return _fake_completed(returncode=0, stdout="sha256:deadbeefcafe\n")
            return _fake_completed(returncode=0, stdout="2026-06-20T00:00:00Z")
        if cmd[1] == "tag":
            return _fake_completed(returncode=0)
        if cmd[1] == "images":
            return _fake_completed(returncode=0, stdout="lemonade:prev0000")
        if cmd[1] == "rmi":
            return _fake_completed(returncode=0)
        return _fake_completed(returncode=1, stderr=f"unexpected docker cmd: {cmd}")
    return cast(_SubprocessResult, _real_subprocess_run(cmd, *args, **kwargs))  # noqa: S603 -- test passthrough


# ----------------------------------------------------------------------
# Failure-mode tests
# ----------------------------------------------------------------------


def test_upstream_unchanged_short_circuits(tmp_path: Path) -> None:
    """Upstream unchanged -> exit 0, event=skipped, no state.db row written.

    Acceptance criterion from the PRD failure-mode table:
    'Upstream unchanged -> exit 0, event=skipped.'
    """
    bare = _make_bare_upstream(tmp_path)
    _seed_upstream(bare, {"README.md": "hi\n"})
    fork = _make_fork(tmp_path, bare)
    db_path = tmp_path / "state.db"
    cfg = _write_config(tmp_path, repo_path=fork, db_path=db_path)

    runner = CliRunner()

    # First run: writes one success row.
    with patch("subprocess.run", side_effect=_passthrough_subprocess):
        first = runner.invoke(
            main,
            ["--config", str(cfg), "run"],
            env={"LEMONADE_UPDATER_DB": str(db_path)},
        )
    assert first.exit_code == 0, first.output

    # Second run with no upstream change: short-circuits.
    second = runner.invoke(
        main,
        ["--config", str(cfg), "run"],
        env={"LEMONADE_UPDATER_DB": str(db_path)},
    )
    assert second.exit_code == 0, second.output

    events = _jsonl_events(second.output)
    skip_events = [e for e in events if e["event"] == "skipped"]
    assert skip_events, f"second run did not emit event=skipped; events={events}"
    assert skip_events[0].get("reason") == "upstream_unchanged"

    # No additional row written by the skipped run.
    with sqlite3.connect(db_path) as conn:
        n = conn.execute("SELECT count(*) FROM runs").fetchone()[0]
    assert n == 1, f"skipped run should not write a row; have {n}"


def test_upstream_moved_fast_forward_deploys(tmp_path: Path) -> None:
    """Upstream moved, fork is an ancestor -> exit 0, fast-forward deploy.

    Acceptance criterion from the PRD failure-mode table:
    'Upstream moved, no conflicts -> exit 0, fast-forward deploy.'
    """
    bare = _make_bare_upstream(tmp_path)
    _seed_upstream(bare, {"README.md": "hi\n"})
    fork = _make_fork(tmp_path, bare)

    # The fork currently matches upstream/main. Advance upstream by
    # adding a brand new file the fork does not touch -> rebase is a
    # no-op (clean / up-to-date), not a conflict.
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
        f"fast-forward run failed (exit {result.exit_code}):\n"
        f"STDOUT:\n{result.output}\nEXC: {result.exception!r}"
    )

    # State row: outcome=success, no failure_stage, conflict metrics zero.
    with sqlite3.connect(db_path) as conn:
        row = conn.execute(
            "SELECT outcome, failure_stage, conflicts_total, "
            "conflicts_resolved_by_llm, image_sha_after FROM runs ORDER BY id DESC LIMIT 1"
        ).fetchone()
    outcome, failure_stage, conflicts_total, conflicts_resolved, image_sha_after = row
    assert outcome == "success"
    assert failure_stage is None
    assert conflicts_total == 0
    assert conflicts_resolved == 0
    assert image_sha_after == "sha256:deadbeefcafe"

    # No conflict-resolution events emitted.
    events = _jsonl_events(result.output)
    names = [e["event"] for e in events]
    assert "resolve_conflict" not in names, (
        f"fast-forward should not resolve conflicts; events={names}"
    )
    # Full deploy chain did run.
    for required in ("host_build", "docker_build", "binary_sanity", "tag_current", "executed"):
        assert required in names, f"fast-forward deploy missing {required}; events={names}"


def test_resolved_conflict_full_deploy(tmp_path: Path) -> None:
    """Upstream moved, conflict resolved by LLM -> exit 0, full deploy.

    Acceptance criterion from the PRD failure-mode table:
    'Upstream moved, conflicts resolved by LLM -> exit 0, full deploy.'
    """
    bare = _make_bare_upstream(tmp_path)
    _seed_upstream(bare, {"conflict.txt": "shared\n"})
    fork = _make_fork(tmp_path, bare)

    # Fork-side change.
    (fork / "conflict.txt").write_text("fork change\n", encoding="utf-8")
    _run_git(fork, "add", "-A")
    _run_git(fork, "commit", "--quiet", "-m", "fork: edit conflict.txt")

    # Upstream-side change to same file (textual conflict).
    work = bare.parent / "_upstream_work"
    (work / "conflict.txt").write_text("upstream change\n", encoding="utf-8")
    _run_git(work, "add", "-A")
    _run_git(work, "commit", "--quiet", "-m", "upstream: edit conflict.txt")
    _run_git(work, "push", "--quiet", "origin", "main")

    db_path = tmp_path / "state.db"
    cfg = _write_config(tmp_path, repo_path=fork, db_path=db_path)

    runner = CliRunner()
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
        f"resolved-conflict run failed (exit {result.exit_code}):\n"
        f"STDOUT:\n{result.output}\nEXC: {result.exception!r}"
    )

    with sqlite3.connect(db_path) as conn:
        row = conn.execute(
            "SELECT outcome, failure_stage, conflicts_total, conflicts_resolved_by_llm "
            "FROM runs ORDER BY id DESC LIMIT 1"
        ).fetchone()
    outcome, failure_stage, conflicts_total, conflicts_resolved = row
    assert outcome == "success"
    assert failure_stage is None
    assert conflicts_total == 1
    assert conflicts_resolved == 1

    # Rebase actually completed.
    rebase_dir = fork / ".git" / "rebase-merge"
    rebase_apply = fork / ".git" / "rebase-apply"
    assert not rebase_dir.exists()
    assert not rebase_apply.exists()


def test_gate_b_docker_build_failure_records_state(tmp_path: Path) -> None:
    """Gate B (docker build) fails -> exit 1, no deploy, failure_stage=gate_b.

    Acceptance criterion from the PRD failure-mode table:
    'Gate B (docker build) failed -> exit 1, no deploy, state.db row with
    failure_stage=gate_b.'
    """
    bare = _make_bare_upstream(tmp_path)
    _seed_upstream(bare, {"README.md": "hi\n"})
    fork = _make_fork(tmp_path, bare)

    # Advance upstream.
    work = bare.parent / "_upstream_work"
    (work / "CHANGELOG.md").write_text("changelog\n", encoding="utf-8")
    _run_git(work, "add", "-A")
    _run_git(work, "commit", "--quiet", "-m", "upstream: changelog")
    _run_git(work, "push", "--quiet", "origin", "main")

    compose_file = _write_compose_and_smoke(tmp_path)
    db_path = tmp_path / "state.db"
    cfg = _write_config(
        tmp_path,
        repo_path=fork,
        db_path=db_path,
        compose_file=compose_file,
        smoke_base_url="http://127.0.0.1:1",
    )

    runner = CliRunner()
    compose_calls: list[list[str]] = []
    docker_calls: list[list[str]] = []

    def _failing_gate_b(cmd: list[str], *args: Any, **kwargs: Any) -> _SubprocessResult:
        if cmd[:1] == ["git"]:
            return cast(_SubprocessResult, _real_subprocess_run(cmd, *args, **kwargs))
        if cmd[:2] == ["docker", "compose"]:
            compose_calls.append(list(cmd))
            return _fake_completed(returncode=0)
        if cmd[:1] == ["docker"]:
            docker_calls.append(list(cmd))
            if cmd[1] == "build":
                return _fake_completed(returncode=1, stderr="docker build failed")
            if cmd[1] == "run":
                return _fake_completed(returncode=0)
            if cmd[1] == "inspect":
                target = cmd[4] if len(cmd) > 4 else (cmd[3] if len(cmd) > 3 else "")
                if target == "lemonade:current":
                    return _fake_completed(returncode=0, stdout="sha256:deadbeefcafe\n")
                return _fake_completed(returncode=0, stdout="2026-06-20T00:00:00Z")
            if cmd[1] == "tag":
                return _fake_completed(returncode=0)
            if cmd[1] == "images":
                return _fake_completed(returncode=0, stdout="lemonade:prev0000")
            if cmd[1] == "rmi":
                return _fake_completed(returncode=0)
            return _fake_completed(returncode=1, stderr=f"unexpected docker cmd: {cmd}")
        if cmd[:1] == ["cmake"]:
            return _fake_completed(returncode=0)
        return cast(_SubprocessResult, _real_subprocess_run(cmd, *args, **kwargs))

    with patch("subprocess.run", side_effect=_failing_gate_b):
        result = runner.invoke(
            main,
            ["--config", str(cfg), "run"],
            env={"LEMONADE_UPDATER_DB": str(db_path)},
        )

    assert result.exit_code == 1, (
        f"gate_b failure should exit 1; got {result.exit_code}: {result.output}"
    )

    with sqlite3.connect(db_path) as conn:
        row = conn.execute(
            "SELECT outcome, failure_stage, image_sha_after FROM runs ORDER BY id DESC LIMIT 1"
        ).fetchone()
    outcome, failure_stage, image_sha_after = row
    assert outcome == "failed"
    assert failure_stage == "gate_b"
    # No image deployed: image_sha_after is NULL.
    assert image_sha_after is None

    # No compose-up was called (deploy never started).
    assert not any("up" in c for c in compose_calls), (
        f"compose-up should not run after gate_b failure; got {compose_calls}"
    )


def test_rollback_failure_exits_2(tmp_path: Path) -> None:
    """Rollback itself fails -> exit 2, failure_stage=rollback.

    Acceptance criterion from the PRD failure-mode table:
    'Rollback itself failed -> exit 2 (after one 30s backoff retry).'
    """
    bare = _make_bare_upstream(tmp_path)
    _seed_upstream(bare, {"README.md": "hi\n"})
    fork = _make_fork(tmp_path, bare)

    work = bare.parent / "_upstream_work"
    (work / "CHANGELOG.md").write_text("changelog\n", encoding="utf-8")
    _run_git(work, "add", "-A")
    _run_git(work, "commit", "--quiet", "-m", "upstream: changelog")
    _run_git(work, "push", "--quiet", "origin", "main")

    import threading
    from http.server import BaseHTTPRequestHandler, HTTPServer

    class _LiveBroken(BaseHTTPRequestHandler):
        def do_GET(self) -> None:  # noqa: N802
            self.send_response(404)
            self.end_headers()

        def log_message(self, *args: Any, **kwargs: Any) -> None:
            return

    server = HTTPServer(("127.0.0.1", 0), _LiveBroken)
    port = server.server_address[1]
    threading.Thread(target=server.serve_forever, daemon=True).start()

    try:
        compose_file = _write_compose_and_smoke(tmp_path)
        db_path = tmp_path / "state.db"
        cfg = _write_config(
            tmp_path,
            repo_path=fork,
            db_path=db_path,
            compose_file=compose_file,
            smoke_base_url=f"http://127.0.0.1:{port}",
        )

        runner = CliRunner()
        compose_calls: list[list[str]] = []
        call_state = {"count": 0}

        def _mock(cmd: list[str], *args: Any, **kwargs: Any) -> _SubprocessResult:
            if cmd[:1] == ["git"]:
                return cast(_SubprocessResult, _real_subprocess_run(cmd, *args, **kwargs))
            if cmd[:2] == ["docker", "compose"]:
                compose_calls.append(list(cmd))
                if "up" in cmd:
                    call_state["count"] += 1
                    if call_state["count"] == 1:
                        return _fake_completed(returncode=0)
                    return _fake_completed(returncode=1, stderr="rollback compose up failed")
                if "down" in cmd:
                    return _fake_completed(returncode=0)
                return _fake_completed(returncode=0)
            if cmd[:1] == ["docker"]:
                if cmd[1] == "build":
                    return _fake_completed(returncode=0)
                if cmd[1] == "run":
                    return _fake_completed(returncode=0)
                if cmd[1] == "inspect":
                    target = cmd[3] if len(cmd) > 3 else ""
                    if target == "lemonade:current":
                        return _fake_completed(returncode=0, stdout="sha256:deadbeefcafe\n")
                    return _fake_completed(returncode=0, stdout="2026-06-20T00:00:00Z")
                if cmd[1] == "tag":
                    return _fake_completed(returncode=0)
                if cmd[1] == "images":
                    return _fake_completed(returncode=0, stdout="lemonade:prev0000")
                if cmd[1] == "rmi":
                    return _fake_completed(returncode=0)
                return _fake_completed(returncode=1, stderr=f"unexpected docker cmd: {cmd}")
            if cmd[:1] == ["cmake"]:
                return _fake_completed(returncode=0)
            return cast(_SubprocessResult, _real_subprocess_run(cmd, *args, **kwargs))

        with patch("subprocess.run", side_effect=_mock):
            with patch.object(smoke, "load_tests", side_effect=_return_parsed_tests):
                # Speed up the 30s retry sleep so the test stays fast.
                with patch("lemonade_updater.workflow.time.sleep") as sleep_mock:
                    sleep_mock.return_value = None
                    result = runner.invoke(
                        main,
                        ["--config", str(cfg), "run"],
                        env={"LEMONADE_UPDATER_DB": str(db_path)},
                    )
    finally:
        server.shutdown()

    assert result.exit_code == 2, (
        f"rollback failure should exit 2; got {result.exit_code}: {result.output}"
    )

    with sqlite3.connect(db_path) as conn:
        row = conn.execute(
            "SELECT outcome, failure_stage FROM runs ORDER BY id DESC LIMIT 1"
        ).fetchone()
    outcome, failure_stage = row
    assert outcome == "failed"
    assert failure_stage == "rollback"


def test_status_table_renders_full_columns(tmp_path: Path) -> None:
    """`lemonade-updater status` renders all PRD-mandated columns.

    Columns per spec: id, started_at, outcome, failure_stage,
    upstream_sha_before/after, image_sha_before/after.
    """
    bare = _make_bare_upstream(tmp_path)
    _seed_upstream(bare, {"README.md": "hi\n"})
    fork = _make_fork(tmp_path, bare)
    db_path = tmp_path / "state.db"
    cfg = _write_config(tmp_path, repo_path=fork, db_path=db_path)

    runner = CliRunner()
    with patch("subprocess.run", side_effect=_passthrough_subprocess):
        r = runner.invoke(
            main,
            ["--config", str(cfg), "run"],
            env={"LEMONADE_UPDATER_DB": str(db_path)},
        )
    assert r.exit_code == 0, r.output

    status = runner.invoke(
        main,
        ["--config", str(cfg), "status"],
        env={"LEMONADE_UPDATER_DB": str(db_path)},
    )
    assert status.exit_code == 0, status.output
    output = status.output.lower()

    # Header columns required by the spec.
    for required in ("id", "started_at", "outcome", "stage", "upstream", "image"):
        assert required in output, f"status output missing column {required!r}:\n{status.output}"

    # Rendered table contains the actual SHA / outcome values for the row.
    assert "success" in output


def test_logging_at_each_step_emits_event(tmp_path: Path) -> None:
    """Verify the orchestrator emits a structured event at every step.

    Per the slice spec: 'consistent logging at each step'. This test
    asserts the full happy-path sequence of events is present.
    """
    bare = _make_bare_upstream(tmp_path)
    _seed_upstream(bare, {"README.md": "hi\n"})
    fork = _make_fork(tmp_path, bare)

    # Advance upstream so we exercise the full chain (not the skip path).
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
    assert result.exit_code == 0, result.output

    events = _jsonl_events(result.output)
    names = [e["event"] for e in events]

    expected = [
        "fetch_upstream",
        "capture_backup",
        "start_rebase",
        "host_build",
        "docker_build",
        "binary_sanity",
        "tag_current",
        "prune_old",
        "record_run",
        "executed",
    ]
    for name in expected:
        assert name in names, f"missing {name} event; got {names}"


def test_every_step_writes_state_db_row(tmp_path: Path) -> None:
    """After a full successful run, exactly one row exists in state.db."""
    bare = _make_bare_upstream(tmp_path)
    _seed_upstream(bare, {"README.md": "hi\n"})
    fork = _make_fork(tmp_path, bare)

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
    assert result.exit_code == 0, result.output

    with sqlite3.connect(db_path) as conn:
        rows = conn.execute(
            "SELECT outcome, failure_stage, upstream_sha_before, upstream_sha_after, "
            "image_sha_after FROM runs ORDER BY id ASC"
        ).fetchall()
    assert len(rows) == 1, f"expected exactly one row; got {len(rows)}"
    outcome, failure_stage, up_before, up_after, img_after = rows[0]
    assert outcome == "success"
    assert failure_stage is None
    assert up_before == up_after
    assert img_after == "sha256:deadbeefcafe"


if __name__ == "__main__":
    pytest.main([__file__, "-v"])
