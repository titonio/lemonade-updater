"""Tests for slice 017: rocmfp4-specific smoke runner.

The rocmfp4 smoke fires only when:

1. The operator has configured ``[smoke] rocmfp4_recipe = <name>`` in
   config.ini (i.e. ``recipe`` is not None / not empty), AND
2. ``rocmfp4_sha_after != rocmfp4_sha_before`` for this Run.

These tests mock at the HTTP boundary (real local HTTP server) so the
runner is exercised through its public surface. The helper returns a
``(SmokeResult, status)`` pair: ``status`` is one of ``"skipped"``
(no HTTP call was made) or ``"executed"`` (HTTP call was made).
"""

from __future__ import annotations

import json
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from typing import Any

import pytest

from lemonade_updater import smoke


def _start_server(handler_cls: type[BaseHTTPRequestHandler]) -> tuple[HTTPServer, str]:
    """Start a server on an ephemeral port; return (server, base_url)."""
    server = HTTPServer(("127.0.0.1", 0), handler_cls)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return server, f"http://127.0.0.1:{port}"


class _CountingPostHandler(BaseHTTPRequestHandler):
    """Count POST requests to /v1/chat/completions; reply 200."""

    counter = 0  # mutated by tests via the closure below

    def do_POST(self) -> None:  # noqa: N802 -- stdlib name
        length = int(self.headers.get("Content-Length", "0"))
        raw = self.rfile.read(length) if length else b""
        try:
            parsed = json.loads(raw)
        except json.JSONDecodeError:
            parsed = {"_raw": raw.decode("utf-8", errors="replace")}
        # Echo back the parsed body so tests can assert on what was sent.
        payload = json.dumps({"echo": parsed, "hits": type(self).counter}).encode("utf-8")
        type(self).counter += 1
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)

    def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
        return


def test_rocmfp4_smoke_skipped_when_sha_unchanged() -> None:
    """recipe set + before == after -> no HTTP call, status='skipped'."""
    _CountingPostHandler.counter = 0

    class H(_CountingPostHandler):
        counter = 0

    server, base_url = _start_server(H)
    try:
        result, status = smoke.run_rocmfp4_smoke_if_changed(
            recipe="Qwen3.6-27B-ROCmFP4",
            sha_before="sha-abc",
            sha_after="sha-abc",
            base_url=base_url,
        )
    finally:
        server.shutdown()

    assert status == "skipped", f"expected status=skipped, got {status!r}"
    assert result.passed is True, f"expected passing empty result, got failures={result.failures!r}"
    assert result.failures == []
    assert H.counter == 0, "rocmfp4 smoke made an HTTP call despite SHA unchanged"


def test_rocmfp4_smoke_skipped_when_recipe_is_none() -> None:
    """recipe is None -> no HTTP call regardless of SHAs, status='skipped'."""

    class H(_CountingPostHandler):
        counter = 0

    server, base_url = _start_server(H)
    try:
        result, status = smoke.run_rocmfp4_smoke_if_changed(
            recipe=None,
            sha_before="sha-abc",
            sha_after="sha-xyz",
            base_url=base_url,
        )
    finally:
        server.shutdown()

    assert status == "skipped"
    assert result.passed is True
    assert H.counter == 0


def test_rocmfp4_smoke_skipped_when_recipe_is_empty() -> None:
    """recipe is empty string -> no HTTP call, status='skipped'."""

    class H(_CountingPostHandler):
        counter = 0

    server, base_url = _start_server(H)
    try:
        result, status = smoke.run_rocmfp4_smoke_if_changed(
            recipe="",
            sha_before="sha-abc",
            sha_after="sha-xyz",
            base_url=base_url,
        )
    finally:
        server.shutdown()

    assert status == "skipped"
    assert result.passed is True
    assert H.counter == 0


class _RecordingPostHandler(BaseHTTPRequestHandler):
    """Record the parsed POST body so tests can assert on what was sent."""

    def __init__(self, *args: Any, sink: list[dict[str, Any]], **kwargs: Any) -> None:
        self._sink = sink
        super().__init__(*args, **kwargs)

    def do_POST(self) -> None:  # noqa: N802 -- stdlib name
        length = int(self.headers.get("Content-Length", "0"))
        raw = self.rfile.read(length) if length else b""
        try:
            parsed = json.loads(raw)
        except json.JSONDecodeError:
            parsed = {"_raw": raw.decode("utf-8", errors="replace")}
        self._sink.append(parsed)
        payload = json.dumps({"echo": parsed}).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)

    def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
        return


def _start_recording_server() -> tuple[HTTPServer, str, list[dict[str, Any]]]:
    """Start a recording POST server; return (server, base_url, sink)."""
    sink: list[dict[str, Any]] = []

    def _factory(*args: Any, **kwargs: Any) -> _RecordingPostHandler:
        return _RecordingPostHandler(*args, sink=sink, **kwargs)

    server = HTTPServer(("127.0.0.1", 0), _factory)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return server, f"http://127.0.0.1:{port}", sink


def test_rocmfp4_smoke_fires_when_recipe_set_and_sha_changed() -> None:
    """recipe set + before != after -> HTTP POST to /v1/chat/completions
    with the recipe in the body. status='executed', result.passed=True.
    """
    server, base_url, sink = _start_recording_server()
    try:
        result, status = smoke.run_rocmfp4_smoke_if_changed(
            recipe="Qwen3.6-27B-ROCmFP4",
            sha_before="sha-before",
            sha_after="sha-after",
            base_url=base_url,
        )
    finally:
        server.shutdown()

    assert status == "executed", f"expected status=executed, got {status!r}"
    assert result.passed is True, f"expected passing result, got failures={result.failures!r}"
    assert len(sink) == 1, f"expected exactly one HTTP POST, got {len(sink)}"
    body = sink[0]
    assert body.get("model") == "Qwen3.6-27B-ROCmFP4"
    # Verify the path was correct (the handler saw the body).
    assert "messages" in body


def test_rocmfp4_smoke_fires_when_sha_before_is_none() -> None:
    """First-time run (sha_before=None, sha_after set) -> smoke fires."""
    server, base_url, sink = _start_recording_server()
    try:
        result, status = smoke.run_rocmfp4_smoke_if_changed(
            recipe="Qwen3.6-27B-ROCmFP4",
            sha_before=None,
            sha_after="sha-after",
            base_url=base_url,
        )
    finally:
        server.shutdown()

    assert status == "executed"
    assert result.passed is True
    assert len(sink) == 1


def test_rocmfp4_smoke_failure_returns_executed_status() -> None:
    """When the server returns 500, result.passed=False but status='executed'."""

    class _ServerErrorHandler(BaseHTTPRequestHandler):
        def do_POST(self) -> None:  # noqa: N802
            length = int(self.headers.get("Content-Length", "0"))
            _ = self.rfile.read(length) if length else b""
            self.send_response(500)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(b'{"error":"boom"}')

        def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
            return

    server, base_url = _start_server(_ServerErrorHandler)
    try:
        result, status = smoke.run_rocmfp4_smoke_if_changed(
            recipe="Qwen3.6-27B-ROCmFP4",
            sha_before="sha-before",
            sha_after="sha-after",
            base_url=base_url,
        )
    finally:
        server.shutdown()

    assert status == "executed"
    assert result.passed is False
    assert len(result.failures) == 1
    assert result.failures[0].reason == "status_mismatch"


if __name__ == "__main__":
    pytest.main([__file__, "-v"])
