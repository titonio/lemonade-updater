"""Tests for the slice 012 production smoke-tests.yaml fixture.

The spec requires a ``smoke-tests.yaml`` that:

- Hits ``GET /live`` (liveness probe).
- Hits ``POST /v1/chat/completions`` with a tiny prompt that
  reliably returns 200 within ~10s on a freshly-deployed lemonade
  with a small model pre-loaded.

The fixture lives at ``docs/production-smoke-tests.yaml`` (not
under ``fixtures/lemonade/`` which is the real lemonade clone and
is gitignored). Operators copy it to ``smoke-tests.yaml`` next
to their docker-compose file.
"""

from __future__ import annotations

from pathlib import Path

from lemonade_updater import smoke

FIXTURE_PATH = (
    Path(__file__).resolve().parent.parent.parent / "docs" / "production-smoke-tests.yaml"
)


def test_production_smoke_tests_yaml_loads() -> None:
    """The production fixture parses into a non-empty list of SmokeTest."""
    assert FIXTURE_PATH.exists(), f"production smoke-tests fixture missing at {FIXTURE_PATH}"
    tests = smoke.load_tests(FIXTURE_PATH)
    assert len(tests) >= 2, f"production smoke-tests.yaml should have >= 2 tests; got {len(tests)}"


def test_production_smoke_tests_yaml_includes_live_probe() -> None:
    """The fixture must include a ``GET /live`` probe."""
    tests = smoke.load_tests(FIXTURE_PATH)
    methods_paths = [(t.method, t.path) for t in tests]
    assert (
        "GET",
        "/live",
    ) in methods_paths, f"production smoke-tests.yaml missing GET /live probe; got {methods_paths}"


def test_production_smoke_tests_yaml_includes_tiny_chat_completion() -> None:
    """The fixture must include a tiny ``POST /v1/chat/completions`` call."""
    tests = smoke.load_tests(FIXTURE_PATH)
    chat_tests = [t for t in tests if t.method == "POST" and t.path == "/v1/chat/completions"]
    assert chat_tests, (
        f"production smoke-tests.yaml missing POST /v1/chat/completions; got {tests!r}"
    )
    chat = chat_tests[0]
    # The prompt is "hi" (or similar tiny string) so a small model
    # returns within the timeout.
    messages = chat.body.get("messages", [])
    assert messages, f"chat-completions probe must carry messages; got {chat.body!r}"
    user_messages = [m for m in messages if m.get("role") == "user"]
    assert user_messages, f"chat-completions probe must have a user message; got {messages!r}"
    assert isinstance(user_messages[0].get("content"), str), (
        f"user message content must be a string; got {user_messages[0]!r}"
    )
    # Tiny = short content. Per the spec we want a small prompt that
    # returns within 10s on a freshly-deployed container.
    assert len(user_messages[0]["content"]) <= 32, (
        f"production chat-completions prompt should be tiny; got {user_messages[0]!r}"
    )
    # Timeout <= 10s per the spec.
    assert chat.timeout_seconds <= 10.0, (
        f"production chat-completions timeout should be <= 10s; got {chat.timeout_seconds!r}"
    )
