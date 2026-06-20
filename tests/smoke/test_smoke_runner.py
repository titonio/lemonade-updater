"""Smoke runner tests for slice 010 (Gate C).

Each test stands up a tiny HTTP server on an ephemeral loopback port,
points :func:`lemonade_updater.smoke.run_tests` at it, and asserts
on the returned :class:`SmokeResult`.
"""

from __future__ import annotations

import json
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from typing import Any

import pytest

from lemonade_updater import smoke


class _LiveHandler(BaseHTTPRequestHandler):
    """A minimal handler that 200s on /live and 404s on everything else."""

    def do_GET(self) -> None:  # noqa: N802 -- stdlib name
        if self.path == "/live":
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(b'{"status":"live"}')
        else:
            self.send_response(404)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(b'{"error":"not found"}')

    def log_message(self, format: str, *args: Any) -> None:  # noqa: A002 -- stdlib signature
        # Silence the test server's default stderr logging.
        return


def _start_server(handler_cls: type[BaseHTTPRequestHandler]) -> tuple[HTTPServer, str]:
    """Start a server on an ephemeral port; return (server, base_url)."""
    server = HTTPServer(("127.0.0.1", 0), handler_cls)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return server, f"http://127.0.0.1:{port}"


def test_get_live_passes() -> None:
    """A GET /live returning 200 yields a passing SmokeResult."""
    server, base_url = _start_server(_LiveHandler)
    try:
        test = smoke.SmokeTest(
            name="live-probe",
            method="GET",
            path="/live",
            headers={},
            body={},
            expected_status=200,
            timeout_seconds=2.0,
        )
        result = smoke.run_tests([test], base_url)
    finally:
        server.shutdown()

    assert result.passed is True, f"expected passed=True, got failures={result.failures!r}"
    assert result.failures == []
    assert result.duration_seconds >= 0.0


def _write_minimal_yaml(tmp_path: Path) -> Path:
    """Write a tiny smoke-tests.yaml and return its path."""
    path = tmp_path / "smoke-tests.yaml"
    path.write_text(
        "- name: live-probe\n"
        "  method: GET\n"
        "  path: /live\n"
        "  headers: {}\n"
        "  body: {}\n"
        "  expected_status: 200\n"
        "  timeout_seconds: 5.0\n",
        encoding="utf-8",
    )
    return path


def test_load_tests_parses_yaml(tmp_path: Path) -> None:
    """load_tests returns one SmokeTest per list entry, schema-validated."""
    path = _write_minimal_yaml(tmp_path)
    tests = smoke.load_tests(path)
    assert len(tests) == 1
    assert tests[0].name == "live-probe"
    assert tests[0].method == "GET"
    assert tests[0].path == "/live"
    assert tests[0].expected_status == 200
    assert tests[0].timeout_seconds == 5.0


def test_post_chat_completions_passes() -> None:
    """POST /v1/chat/completions with a tiny body returns 200 -> passed.

    The fake server echoes the request body back in JSON form so the
    test can assert that the runner JSON-encoded the body correctly.
    """

    class _EchoPostHandler(BaseHTTPRequestHandler):
        def do_POST(self) -> None:  # noqa: N802 -- stdlib name
            length = int(self.headers.get("Content-Length", "0"))
            raw = self.rfile.read(length) if length else b""
            try:
                parsed = json.loads(raw)
            except json.JSONDecodeError:
                parsed = {"_raw": raw.decode("utf-8", errors="replace")}
            payload = json.dumps({"echo": parsed}).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)

        def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
            return

    server, base_url = _start_server(_EchoPostHandler)
    try:
        test = smoke.SmokeTest(
            name="chat-probe",
            method="POST",
            path="/v1/chat/completions",
            headers={"X-Probe": "smoke"},
            body={"model": "lemonade", "messages": [{"role": "user", "content": "hi"}]},
            expected_status=200,
            timeout_seconds=2.0,
        )
        result = smoke.run_tests([test], base_url)
    finally:
        server.shutdown()

    assert result.passed is True, f"expected passed=True; failures={result.failures!r}"
    assert result.failures == []


def test_timeout_triggers_failure() -> None:
    """A hanging server causes the smoke result to fail (timeout)."""

    class _HangingHandler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:  # noqa: N802 -- stdlib name
            # Sleep just longer than the test's timeout, then close
            # without sending anything. The runner must time out first.
            try:
                self.connection.settimeout(5.0)
            except Exception:
                pass
            try:
                # Sleep past the test's 0.2s timeout.
                import time as _time

                _time.sleep(0.8)
                self.send_response(200)
                self.end_headers()
            except (BrokenPipeError, ConnectionResetError):
                return

        def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
            return

    server, base_url = _start_server(_HangingHandler)
    try:
        test = smoke.SmokeTest(
            name="hang-probe",
            method="GET",
            path="/slow",
            headers={},
            body={},
            expected_status=200,
            timeout_seconds=0.2,
        )
        result = smoke.run_tests([test], base_url)
    finally:
        server.shutdown()

    assert result.passed is False
    assert len(result.failures) == 1
    failure = result.failures[0]
    assert failure.test_name == "hang-probe"
    assert failure.reason == "timeout"


def test_post_body_invalid_status_records_failure(tmp_path: Path) -> None:
    """Status mismatch on a smoke test produces a TestFailure."""

    class _AlwaysOkHandler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:  # noqa: N802
            self.send_response(200)
            self.end_headers()
            self.wfile.write(b"ok")

        def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
            return

    server, base_url = _start_server(_AlwaysOkHandler)
    try:
        # Server returns 200; test expects 503 -> status_mismatch failure.
        test = smoke.SmokeTest(
            name="mismatch",
            method="GET",
            path="/anything",
            headers={},
            body={},
            expected_status=503,
            timeout_seconds=2.0,
        )
        result = smoke.run_tests([test], base_url)
    finally:
        server.shutdown()

    assert result.passed is False
    assert len(result.failures) == 1
    failure = result.failures[0]
    assert failure.test_name == "mismatch"
    assert failure.reason == "status_mismatch"


if __name__ == "__main__":
    pytest.main([__file__, "-v"])
