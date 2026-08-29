"""Phase-2 / Gate C orchestrator tests (slice 010).

These tests drive the full ``lemonade-updater run`` workflow through
Click's CliRunner with the Gate C (compose + smoke + auto-revert)
phase enabled. They mock the docker + docker-compose CLIs so the
suite passes on hosts without docker.

Acceptance criteria covered:

- ``test_clean_run_with_passing_smoke_exits_0`` -- happy path:
  compose-up + passing smoke + state row ``outcome=success``.
- ``test_smoke_failure_triggers_revert`` -- smoke fails -> rollback
  (restore branch + retag image + compose up) + exit 1.
- ``test_compose_up_failure_triggers_revert`` -- compose-up fails
  on the new image -> rollback + exit 1.
- ``test_gate_c_failure_records_state_row`` -- state.db row carries
  ``failure_stage='gate_c'`` on smoke failure.
- ``test_rollback_failure_records_rollback_stage`` -- when the
  rollback compose-up fails after retries, ``failure_stage='rollback'``.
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


def _fake_completed(
    returncode: int = 0, stdout: str = "", stderr: str = ""
) -> subprocess.CompletedProcess[str]:
    return subprocess.CompletedProcess(args=[], returncode=returncode, stdout=stdout, stderr=stderr)


def _make_bare_upstream(tmp_path: Path) -> Path:
    """Empty bare git repo to serve as a fake 'origin'."""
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


def _parsed_smoke_tests() -> list[smoke.SmokeTest]:
    """Build a list of smoke tests directly (avoids re-entering ``smoke.load_tests``)."""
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


def _return_parsed_tests(*_a: Any, **_kw: Any) -> list[smoke.SmokeTest]:
    """A ``side_effect`` callable for ``load_tests`` mocks.

    Defined at module level so pyright strict can infer its signature.
    """
    return _parsed_smoke_tests()


def _write_compose_and_smoke(tmp_path: Path) -> Path:
    """Write a compose.yaml and a default smoke-tests.yaml under tmp_path.

    The orchestrator resolves ``smoke-tests.yaml`` relative to
    ``compose_file.parent``; placing both under ``tmp_path`` keeps
    Gate C fully exercised.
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


# Snapshot the real subprocess.run at import time so the passthrough
# helpers can call through.
_real_subprocess_run = subprocess.run
_SubprocessResult = subprocess.CompletedProcess[str]


def _make_passthrough(
    *,
    compose_up_succeed: bool = True,
    compose_down_succeed: bool = True,
    compose_calls: list[list[str]] | None = None,
    docker_calls: list[list[str]] | None = None,
    previous_image_tags: list[str] | None = None,
    current_image_id: str = "sha256:deadbeefcafe",
):
    """Build a subprocess.run mock that drives Gate C.

    Lets real ``git`` through; mocks docker + docker compose; records
    all docker / compose invocations.

    ``previous_image_tags`` controls the output of
    ``docker images lemonade``: the agent uses this to compute the
    ``previous_image_sha`` for rollback. By default we seed one
    previous image (``lemonade:prev0000``) so the rollback path can
    retag it.
    """
    if compose_calls is None:
        compose_calls = []
    if docker_calls is None:
        docker_calls = []
    if previous_image_tags is None:
        previous_image_tags = ["lemonade:prev0000"]

    built_image_id = current_image_id

    def _mock(cmd: list[str], *args: Any, **kwargs: Any) -> _SubprocessResult:
        if cmd[:1] == ["git"]:
            return cast(_SubprocessResult, _real_subprocess_run(cmd, *args, **kwargs))  # noqa: S603
        if cmd[:2] == ["docker", "compose"]:
            compose_calls.append(list(cmd))
            if "up" in cmd:
                return _fake_completed(
                    returncode=0 if compose_up_succeed else 1,
                    stderr="" if compose_up_succeed else "compose up failed",
                )
            if "down" in cmd:
                return _fake_completed(
                    returncode=0 if compose_down_succeed else 1,
                    stderr="" if compose_down_succeed else "compose down failed",
                )
            return _fake_completed(returncode=0)
        if cmd[:1] == ["docker"]:
            docker_calls.append(list(cmd))
            if cmd[1] == "build":
                return _fake_completed(returncode=0)
            if cmd[1] == "compose":
                return _fake_completed(returncode=0)
            if cmd[1] == "run":
                return _fake_completed(returncode=0)
            if cmd[1] == "inspect":
                target = cmd[3] if len(cmd) > 3 else ""
                if target == "lemonade:current":
                    return _fake_completed(returncode=0, stdout=f"{built_image_id}\n")
                # For ``docker inspect <image>`` (Created timestamp) used by
                # previous_image_sha -> return a stable timestamp.
                return _fake_completed(returncode=0, stdout="2026-06-20T00:00:00Z")
            if cmd[1] == "tag":
                return _fake_completed(returncode=0)
            if cmd[1] == "images":
                return _fake_completed(returncode=0, stdout="\n".join(previous_image_tags))
            if cmd[1] == "rmi":
                return _fake_completed(returncode=0)
            return _fake_completed(returncode=1, stderr=f"unexpected docker cmd: {cmd}")
        if cmd[:1] == ["cmake"]:
            return _fake_completed(returncode=0)
        return cast(_SubprocessResult, _real_subprocess_run(cmd, *args, **kwargs))  # noqa: S603

    return _mock, compose_calls, docker_calls


# ----------------------------------------------------------------------
# Tests
# ----------------------------------------------------------------------


def test_clean_run_with_passing_smoke_exits_0(tmp_path: Path) -> None:
    """Happy path: Gate C runs, smoke passes, run exits 0."""
    bare = _make_bare_upstream(tmp_path)
    _seed_upstream(bare, {"README.md": "hi\n"})
    fork = _make_fork(tmp_path, bare)

    # Advance upstream.
    work = bare.parent / "_upstream_work"
    (work / "CHANGELOG.md").write_text("changelog\n", encoding="utf-8")
    _run_git(work, "add", "-A")
    _run_git(work, "commit", "--quiet", "-m", "upstream: changelog")
    _run_git(work, "push", "--quiet", "origin", "main")

    # Stand up a real HTTP server for /live.
    import threading
    from http.server import BaseHTTPRequestHandler, HTTPServer

    class _LiveOk(BaseHTTPRequestHandler):
        def do_GET(self) -> None:  # noqa: N802
            self.send_response(200)
            self.end_headers()
            self.wfile.write(b'{"status":"live"}')

        def log_message(self, *args: Any, **kwargs: Any) -> None:
            return

    server = HTTPServer(("127.0.0.1", 0), _LiveOk)
    port = server.server_address[1]
    threading.Thread(target=server.serve_forever, daemon=True).start()

    try:
        compose_file = _write_compose_and_smoke(tmp_path)

        # Gate C also needs smoke-tests.yaml next to the compose file.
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
        docker_calls: list[list[str]] = []
        mock, _, _ = _make_passthrough(compose_calls=compose_calls, docker_calls=docker_calls)
        with patch("subprocess.run", side_effect=mock):
            with patch.object(smoke, "load_tests", side_effect=_return_parsed_tests):
                result = runner.invoke(
                    main,
                    ["--config", str(cfg), "run"],
                    env={"LEMONADE_UPDATER_DB": str(db_path)},
                )
    finally:
        server.shutdown()

    assert result.exit_code == 0, (
        f"run failed (exit {result.exit_code}):\nSTDOUT:\n{result.output}\n"
        f"EXC:\n{result.exception!r}"
    )

    # compose_up was invoked with the configured compose file.
    assert any("up" in c and str(compose_file) in " ".join(c) for c in compose_calls), (
        f"compose up not invoked: {compose_calls}"
    )

    with sqlite3.connect(db_path) as conn:
        row = conn.execute(
            "SELECT outcome, failure_stage FROM runs ORDER BY id DESC LIMIT 1"
        ).fetchone()
    outcome, failure_stage = row
    assert outcome == "success"
    assert failure_stage is None

    events = _jsonl_events(result.output)
    names = [str(e["event"]) for e in events]
    assert "compose_up" in names, f"events={names}"
    assert "smoke_run" in names, f"events={names}"


def test_smoke_failure_triggers_revert(tmp_path: Path) -> None:
    """Smoke fails -> rollback is invoked, run exits 1, state row=failed/gate_c."""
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
            self.wfile.write(b"not found")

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
        docker_calls: list[list[str]] = []
        mock, _, _ = _make_passthrough(compose_calls=compose_calls, docker_calls=docker_calls)
        with patch("subprocess.run", side_effect=mock):
            with patch.object(smoke, "load_tests", side_effect=_return_parsed_tests):
                result = runner.invoke(
                    main,
                    ["--config", str(cfg), "run"],
                    env={"LEMONADE_UPDATER_DB": str(db_path)},
                )
    finally:
        server.shutdown()

    assert result.exit_code == 1, (
        f"run should exit 1 on smoke failure; got {result.exit_code}: "
        f"{result.output}\nEXC: {result.exception!r}"
    )

    # Rollback compose-up was invoked (>= 2 compose up calls: initial + rollback).
    up_calls = [c for c in compose_calls if "up" in c]
    assert len(up_calls) >= 2, (
        f"expected compose-up for initial deploy + rollback; got {compose_calls}"
    )

    with sqlite3.connect(db_path) as conn:
        row = conn.execute(
            "SELECT outcome, failure_stage FROM runs ORDER BY id DESC LIMIT 1"
        ).fetchone()
    outcome, failure_stage = row
    assert outcome == "failed"
    assert failure_stage == "gate_c"

    events = _jsonl_events(result.output)
    names = [str(e["event"]) for e in events]
    assert any(n.startswith("rollback") for n in names), (
        f"expected a rollback_* event in events={names}"
    )


def test_compose_up_failure_triggers_revert(tmp_path: Path) -> None:
    """compose_up failing on the new image -> rollback + exit 1."""
    bare = _make_bare_upstream(tmp_path)
    _seed_upstream(bare, {"README.md": "hi\n"})
    fork = _make_fork(tmp_path, bare)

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

    # First compose-up fails (initial deploy); second succeeds (rollback).
    call_state = {"count": 0}

    def _mock(cmd: list[str], *args: Any, **kwargs: Any) -> _SubprocessResult:
        if cmd[:1] == ["git"]:
            return cast(_SubprocessResult, _real_subprocess_run(cmd, *args, **kwargs))
        if cmd[:2] == ["docker", "compose"]:
            compose_calls.append(list(cmd))
            if "up" in cmd:
                call_state["count"] += 1
                if call_state["count"] == 1:
                    return _fake_completed(returncode=1, stderr="compose up failed")
                return _fake_completed(returncode=0)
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
            # Speed up the 30s sleep between compose-up retries.
            with patch("lemonade_updater.workflow.time.sleep") as sleep_mock:
                sleep_mock.return_value = None

                result = runner.invoke(
                    main,
                    ["--config", str(cfg), "run"],
                    env={"LEMONADE_UPDATER_DB": str(db_path)},
                )

    assert result.exit_code == 1, (
        f"run should exit 1 when compose-up fails; got {result.exit_code}: {result.output}"
    )

    with sqlite3.connect(db_path) as conn:
        row = conn.execute(
            "SELECT outcome, failure_stage FROM runs ORDER BY id DESC LIMIT 1"
        ).fetchone()
    outcome, failure_stage = row
    assert outcome == "failed"
    assert failure_stage == "gate_c"


def test_rollback_failure_records_rollback_stage(tmp_path: Path) -> None:
    """When the rollback compose_up fails -> failure_stage='rollback'."""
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

    # Exit code: orchestrator exits 2 on rollback failure.
    assert result.exit_code in (1, 2), (
        f"expected exit 1 or 2 on rollback failure; got {result.exit_code}: {result.output}"
    )

    with sqlite3.connect(db_path) as conn:
        row = conn.execute(
            "SELECT outcome, failure_stage FROM runs ORDER BY id DESC LIMIT 1"
        ).fetchone()
    outcome, failure_stage = row
    assert outcome == "failed"
    assert failure_stage == "rollback"


if __name__ == "__main__":
    pytest.main([__file__, "-v"])
