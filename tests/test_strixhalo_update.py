"""Tests for the StrixHalo image-refresh step (best-effort install fire)."""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import patch

from lemonade_updater import strixhalo


def test_update_disabled_short_circuits_without_network() -> None:
    status = strixhalo.update("http://localhost:13305", enabled=False)
    assert status == strixhalo.STATUS_DISABLED


def test_update_transport_error_returns_failed_and_does_not_raise() -> None:
    status = strixhalo.update("http://127.0.0.1:1", enabled=True, timeout_seconds=2)
    assert status.startswith("failed:")


def test_update_http_200_returns_success_and_sends_expected_body() -> None:
    fake_resp = SimpleNamespace(status_code=200, text="")
    with patch.object(strixhalo.requests, "post", return_value=fake_resp) as mock_post:
        status = strixhalo.update("http://localhost:13305", enabled=True)
    assert status == strixhalo.STATUS_SUCCESS
    args, kwargs = mock_post.call_args
    assert args[0] == "http://localhost:13305/v1/install"
    assert kwargs["json"] == {
        "recipe": "llamacpp-strixhalo",
        "backend": "vulkan-strixhalo",
        "stream": False,
    }


def test_update_http_error_returns_failed_with_status_code() -> None:
    fake_resp = SimpleNamespace(status_code=400, text="bad recipe")
    with patch.object(strixhalo.requests, "post", return_value=fake_resp):
        status = strixhalo.update("http://localhost:13305", enabled=True)
    assert status == "failed: HTTP 400"
