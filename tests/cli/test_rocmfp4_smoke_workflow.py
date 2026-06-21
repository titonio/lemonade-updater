"""End-to-end workflow tests for slice 017: rocmfp4 smoke runs after default smoke.

These tests drive :func:`lemonade_updater.workflow.run_workflow` through
the Gate C path with a fake ``rocmfp4_sha_after`` (slice 018 will
populate this for real once the staging step lands). The default
smoke is mocked so the rocmfp4 smoke is the only real HTTP request
the test exercises -- we count POSTs to ``/v1/chat/completions`` to
assert the rocmfp4 smoke ran (and only once, AFTER the default
smoke).
"""

from __future__ import annotations

import json
import subprocess
import threading
from collections.abc import Callable
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from typing import Any, cast
from unittest.mock import patch

from lemonade_updater import smoke
from lemonade_updater.config import load_config

# ----------------------------------------------------------------------
# Helpers
# ----------------------------------------------------------------------


def _run_git(cwd: Path, *args: str) -> None:
    subprocess.run(["git", *args], cwd=cwd, check=True)


def _make_bare_upstream(tmp_path: Path) -> Path:
    bare = tmp_path / "upstream.git"
    bare.mkdir()
    _run_git(bare, "init", "--quiet", "--bare", "--initial-branch=main")

    work = tmp_path / "_upstream_work"
    work.mkdir()
    _run_git(work, "init", "--quiet", "--initial-branch=main")
    _run_git(work, "config", "user.email", "fixture@example.com")
    _run_git(work, "config", "user.name", "Fixture")
    (work / "README.md").write_text("hi\n", encoding="utf-8")
    _run_git(work, "add", "-A")
    _run_git(work, "commit", "--quiet", "-m", "initial")
    _run_git(work, "remote", "add", "origin", str(bare))
    _run_git(work, "push", "--quiet", "origin", "main")
    return bare


def _make_fork(tmp_path: Path, bare: Path) -> Path:
    fork = tmp_path / "fork"
    subprocess.run(["git", "clone", "--quiet", str(bare), str(fork)], check=True)
    _run_git(fork, "config", "user.email", "fixture@example.com")
    _run_git(fork, "config", "user.name", "Fork")
    _run_git(fork, "checkout", "--quiet", "-b", "lemonade-fork")
    return fork


def _advance_upstream(bare: Path, files: dict[str, str], message: str) -> None:
    work = bare.parent / "_upstream_work"
    for name, content in files.items():
        (work / name).write_text(content, encoding="utf-8")
    _run_git(work, "add", "-A")
    _run_git(work, "commit", "--quiet", "-m", message)
    _run_git(work, "push", "--quiet", "origin", "main")


def _write_compose_and_smoke(tmp_path: Path) -> Path:
    """Write a compose.yaml and a default smoke-tests.yaml; return compose path."""
    compose_file = tmp_path / "compose.yaml"
    compose_file.write_text(
        "services:\n  app:\n    image: lemonade:current\n", encoding="utf-8"
    )
    smoke_yaml = tmp_path / "smoke-tests.yaml"
    smoke_yaml.write_text(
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


# ----------------------------------------------------------------------
# Handler that records BOTH /live GETs and /v1/chat/completions POSTs in order.
# ----------------------------------------------------------------------


class _RecordingHandler(BaseHTTPRequestHandler):
    """Return 200 on every request; record method+path+body in order."""

    events: list[dict[str, Any]] = []

    def _read_body(self) -> str:
        length = int(self.headers.get("Content-Length", "0"))
        raw = self.rfile.read(length) if length else b""
        return raw.decode("utf-8", errors="replace")

    def do_GET(self) -> None:  # noqa: N802 -- stdlib name
        body = self._read_body()
        type(self).events.append({"method": "GET", "path": self.path, "body": body})
        payload = b'{"status":"live"}'
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)

    def do_POST(self) -> None:  # noqa: N802 -- stdlib name
        body = self._read_body()
        type(self).events.append({"method": "POST", "path": self.path, "body": body})
        try:
            parsed = json.loads(body) if body else {}
        except json.JSONDecodeError:
            parsed = {"_raw": body}
        echo = json.dumps({"echo": parsed}).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(echo)))
        self.end_headers()
        self.wfile.write(echo)

    def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
        return


def _start_recording_server() -> tuple[HTTPServer, int]:
    _RecordingHandler.events = []
    server = HTTPServer(("127.0.0.1", 0), _RecordingHandler)
    port = server.server_address[1]
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server, port


def _subprocess_passthrough(
    compose_calls: list[list[str]],
    docker_calls: list[list[str]],
) -> Callable[..., Any]:
    """Return a subprocess.run mock that absorbs docker/compose but passes git through."""
    real_run = subprocess.run

    def _mock(cmd: list[str], *args: Any, **kwargs: Any) -> Any:
        if cmd[:1] == ["docker"]:
            docker_calls.append(cmd)
            return subprocess.CompletedProcess(args=cmd, returncode=0, stdout="", stderr="")
        if cmd[:2] == ["docker", "compose"] or cmd[:1] == ["docker-compose"]:
            compose_calls.append(cmd)
            return subprocess.CompletedProcess(args=cmd, returncode=0, stdout="", stderr="")
        return cast(Any, real_run(cmd, *args, **kwargs))  # noqa: S603

    return _mock


def _drive_workflow(
    tmp_path: Path,
    *,
    rocmfp4_recipe: str | None,
    rocmfp4_sha_before: str | None,
    rocmfp4_sha_after: str | None,
) -> tuple[list[dict[str, Any]], Any]:
    """Drive ``run_workflow`` directly with the given rocmfp4 wiring.

    Returns ``(server_events, workflow_outcome)``. The workflow is
    called directly (not through Click) so we can pass
    ``rocmfp4_sha_after`` as a keyword argument.
    """
    from lemonade_updater import state, workflow

    bare = _make_bare_upstream(tmp_path)
    fork = _make_fork(tmp_path, bare)
    _advance_upstream(bare, {"CHANGELOG.md": "changelog\n"}, "upstream: changelog")

    server, port = _start_recording_server()
    try:
        compose_file = _write_compose_and_smoke(tmp_path)
        cfg_path = tmp_path / "config.ini"
        recipe_block = (
            f"\n[smoke]\nbase_url = http://127.0.0.1:{port}\n"
            f"rocmfp4_recipe = {rocmfp4_recipe}\n"
            if rocmfp4_recipe
            else f"\n[smoke]\nbase_url = http://127.0.0.1:{port}\n"
        )
        cfg_path.write_text(
            "[lemonade.repo]\n"
            f"path = {fork}\n"
            "[lemonade.rebase]\n"
            "branch = lemonade-fork\n"
            f"[compose]\nfile = {compose_file}\n"
            f"{recipe_block}",
            encoding="utf-8",
        )
        db_path = tmp_path / "state.db"

        # Seed state.db with a successful prior run so the orchestrator
        # sees rocmfp4_sha_before in the last successful row's columns.
        state.init_db(db_path)
        if rocmfp4_sha_before is not None:
            state.record_run(
                db_path,
                started_at="2026-06-20T10:00:00+00:00",
                outcome=state.OUTCOME_SUCCESS,
                rocmfp4_sha_after=rocmfp4_sha_before,
            )

        config = load_config(cfg_path)

        # ``load_tests`` returns a single GET /live -- the default
        # smoke. We want to keep this real so we exercise the order
        # of the rocmfp4 smoke against it.
        default_tests = [
            smoke.SmokeTest(
                name="live-probe",
                method="GET",
                path="/live",
                headers={},
                body={},
                expected_status=200,
                timeout_seconds=5.0,
            ),
        ]

        compose_calls: list[list[str]] = []
        docker_calls: list[list[str]] = []
        mock = _subprocess_passthrough(compose_calls, docker_calls)
        with patch("subprocess.run", side_effect=mock):
            with patch.object(smoke, "load_tests", return_value=default_tests):
                outcome = workflow.run_workflow(
                    config,
                    db_path,
                    rocmfp4_sha_after=rocmfp4_sha_after,
                )
    finally:
        server.shutdown()

    return list(_RecordingHandler.events), outcome


# ----------------------------------------------------------------------
# Slice 017: rocmfp4 smoke runs after default smoke (case c)
# ----------------------------------------------------------------------


def test_rocmfp4_smoke_runs_after_default_smoke_when_sha_changed(tmp_path: Path) -> None:
    """recipe set + sha_after != sha_before -> POST to /v1/chat/completions
    runs AFTER the default GET /live smoke, exactly once.
    """
    server_events, outcome = _drive_workflow(
        tmp_path,
        rocmfp4_recipe="Qwen3.6-27B-ROCmFP4",
        rocmfp4_sha_before="sha-before",
        rocmfp4_sha_after="sha-after",
    )

    methods_paths = [(e["method"], e["path"]) for e in server_events]
    assert ("GET", "/live") in methods_paths, (
        f"default smoke did not run; events={methods_paths}"
    )
    chat_posts = [
        e
        for e in server_events
        if e["method"] == "POST" and e["path"] == "/v1/chat/completions"
    ]
    assert len(chat_posts) == 1, (
        f"expected exactly one rocmfp4 smoke POST, got {len(chat_posts)}; events={methods_paths}"
    )

    # Order: default smoke (GET /live) comes BEFORE the rocmfp4 smoke (POST).
    live_idx = next(i for i, e in enumerate(server_events) if e["method"] == "GET")
    chat_idx = next(i for i, e in enumerate(server_events) if e["method"] == "POST")
    assert live_idx < chat_idx, (
        f"rocmfp4 smoke did not run AFTER default smoke; "
        f"live at {live_idx}, chat at {chat_idx}"
    )

    # The rocmfp4 smoke carried the recipe name in the request body.
    body = json.loads(chat_posts[0]["body"])
    assert body.get("model") == "Qwen3.6-27B-ROCmFP4", (
        f"rocmfp4 smoke did not carry the recipe name; body={body}"
    )

    assert outcome.exit_code == 0, f"workflow did not exit 0; outcome={outcome}"


def test_rocmfp4_smoke_skipped_when_sha_unchanged(tmp_path: Path) -> None:
    """recipe set + sha_after == sha_before -> NO POST to /v1/chat/completions
    from the rocmfp4 smoke. Only the default GET /live smoke runs.
    """
    server_events, outcome = _drive_workflow(
        tmp_path,
        rocmfp4_recipe="Qwen3.6-27B-ROCmFP4",
        rocmfp4_sha_before="sha-same",
        rocmfp4_sha_after="sha-same",
    )

    methods_paths = [(e["method"], e["path"]) for e in server_events]
    chat_posts = [e for e in server_events if e["method"] == "POST"]
    assert chat_posts == [], (
        f"rocmfp4 smoke fired despite SHA delta being zero; events={methods_paths}"
    )
    assert outcome.exit_code == 0


def test_rocmfp4_smoke_skipped_when_recipe_unset(tmp_path: Path) -> None:
    """recipe unset -> NO rocmfp4 POST, even if SHAs would have changed."""
    server_events, outcome = _drive_workflow(
        tmp_path,
        rocmfp4_recipe=None,
        rocmfp4_sha_before=None,
        rocmfp4_sha_after=None,
    )

    chat_posts = [e for e in server_events if e["method"] == "POST"]
    assert chat_posts == [], (
        f"rocmfp4 smoke fired despite recipe being unset; events={server_events}"
    )
    assert outcome.exit_code == 0
