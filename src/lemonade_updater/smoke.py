"""HTTP smoke-test runner (slice 010 / Gate C).

Per CONTEXT.md a smoke test is an HTTP probe defined in
``smoke-tests.yaml``: a method, a path, an expected status, and a
per-request timeout. The runner executes each test against the live
container and reports a structured :class:`SmokeResult`.

Public surface:

- :class:`SmokeTest` -- Pydantic model for one probe.
- :class:`TestFailure` -- Pydantic model for a single failure record.
- :class:`SmokeResult` -- Pydantic model for the aggregate runner
  output (``passed``, ``failures``, ``duration_seconds``).
- :func:`load_tests` -- parse a ``smoke-tests.yaml`` file into a
  list of :class:`SmokeTest`.
- :func:`run_tests` -- execute a list of tests against ``base_url``
  and return a :class:`SmokeResult`.

Failure reasons emitted on :class:`TestFailure`:

- ``"timeout"`` -- ``requests`` raised :class:`requests.Timeout`.
- ``"connection_error"`` -- ``requests`` raised
  :class:`requests.ConnectionError`.
- ``"status_mismatch"`` -- the response status was not equal to
  ``expected_status``.
"""

from __future__ import annotations

import time
from pathlib import Path
from typing import Any, Literal, cast

import requests
import yaml
from pydantic import BaseModel, ConfigDict, Field

Method = Literal["GET", "POST", "PUT", "DELETE"]


class SmokeTest(BaseModel):
    """One HTTP smoke probe.

    Attributes:
        name: Operator-readable label; appears in failure reports.
        method: HTTP method.
        path: URL path, joined with ``base_url`` at run time.
        headers: Extra request headers (added to defaults).
        body: Request body (JSON-encoded for POST / PUT). Ignored
            for GET / DELETE.
        expected_status: The HTTP status the probe must return.
        timeout_seconds: Per-request timeout in seconds.
    """

    model_config = ConfigDict(frozen=True)

    name: str
    method: Method
    path: str
    headers: dict[str, str] = Field(default_factory=dict)
    body: dict[str, Any] = Field(default_factory=dict)
    expected_status: int
    timeout_seconds: float


class TestFailure(BaseModel):
    """One smoke-test failure record.

    Attributes:
        test_name: The ``name`` field of the failing :class:`SmokeTest`.
        reason: One of ``"timeout"``, ``"connection_error"``,
            ``"status_mismatch"``.
        detail: Optional human-readable detail (e.g. expected vs
            actual status code).
    """

    model_config = ConfigDict(frozen=True)

    test_name: str
    reason: str
    detail: str | None = None


class SmokeResult(BaseModel):
    """The aggregate result of one :func:`run_tests` invocation.

    Attributes:
        passed: ``True`` iff every test in the input list passed.
        failures: One :class:`TestFailure` per failed test (empty
            when ``passed=True``).
        duration_seconds: Wall-clock seconds spent in
            :func:`run_tests` (sum of per-test durations).
    """

    model_config = ConfigDict(frozen=True)

    passed: bool
    failures: list[TestFailure]
    duration_seconds: float


def load_tests(path: Path) -> list[SmokeTest]:
    """Parse a ``smoke-tests.yaml`` file into a list of :class:`SmokeTest`.

    The file is expected to contain a YAML list of objects; each
    object is validated against :class:`SmokeTest`. Pydantic
    validation errors propagate.

    Args:
        path: Filesystem path to the YAML file.

    Returns:
        A list of validated :class:`SmokeTest` instances.

    Raises:
        FileNotFoundError: If ``path`` does not exist.
        pydantic.ValidationError: If any entry fails schema validation.
        yaml.YAMLError: If the file is not valid YAML.
    """
    raw = cast("list[object]", yaml.safe_load(path.read_text(encoding="utf-8")))
    out: list[SmokeTest] = []
    for idx, item in enumerate(raw):
        if not isinstance(item, dict):
            raise ValueError(
                f"smoke-tests.yaml at {path}: entry {idx} must be a mapping; "
                f"got {type(item).__name__}"
            )
        out.append(SmokeTest.model_validate(item))
    return out


def _execute_one(test: SmokeTest, base_url: str) -> TestFailure | None:
    """Run one :class:`SmokeTest`; return None on pass, else a :class:`TestFailure`."""
    url = base_url.rstrip("/") + test.path
    headers = dict(test.headers)
    method = test.method.upper()
    json_body: dict[str, Any] | None = test.body if method in ("POST", "PUT") else None

    try:
        response = requests.request(
            method=method,
            url=url,
            headers=headers,
            json=json_body,
            timeout=test.timeout_seconds,
        )
    except requests.Timeout:
        return TestFailure(
            test_name=test.name,
            reason="timeout",
            detail=f"timeout after {test.timeout_seconds}s on {method} {url}",
        )
    except requests.ConnectionError as exc:
        return TestFailure(
            test_name=test.name,
            reason="connection_error",
            detail=f"{method} {url}: {exc!r}",
        )
    except requests.RequestException as exc:
        # Catch-all for any other requests-layer error so the runner
        # never raises mid-loop.
        return TestFailure(
            test_name=test.name,
            reason="connection_error",
            detail=f"{method} {url}: {exc!r}",
        )

    if response.status_code != test.expected_status:
        return TestFailure(
            test_name=test.name,
            reason="status_mismatch",
            detail=(
                f"{method} {url}: expected {test.expected_status}, " f"got {response.status_code}"
            ),
        )
    return None


def run_tests(tests: list[SmokeTest], base_url: str) -> SmokeResult:
    """Execute ``tests`` against ``base_url`` and return a :class:`SmokeResult`.

    Each test runs sequentially with its own per-request timeout
    (``timeout=test.timeout_seconds``). The aggregate
    ``duration_seconds`` is the sum of wall-clock time spent in
    ``requests``.

    Args:
        tests: List of :class:`SmokeTest` to execute (in order).
        base_url: Base URL of the running lemonade server (e.g.
            ``http://localhost:13305``).

    Returns:
        A :class:`SmokeResult` whose ``passed`` is ``True`` iff
        every test returned the expected status. Failures carry
        the structured reason and a human-readable detail.
    """
    failures: list[TestFailure] = []
    started = time.monotonic()
    for test in tests:
        failure = _execute_one(test, base_url)
        if failure is not None:
            failures.append(failure)
    duration = round(time.monotonic() - started, 3)
    return SmokeResult(
        passed=not failures,
        failures=failures,
        duration_seconds=duration,
    )


def run_rocmfp4_smoke_if_changed(
    recipe: str | None,
    sha_before: str | None,
    sha_after: str | None,
    base_url: str,
) -> tuple[SmokeResult, str]:
    """Execute the rocmfp4-specific smoke, gated on a SHA delta.

    Slice 017 wires an opt-in rocmfp4 smoke probe. The probe fires
    ``POST /v1/chat/completions`` against ``base_url`` with the named
    ``recipe`` in the request body. The probe runs only when both
    conditions hold:

    1. ``recipe`` is a non-empty string (operator opted in via
       ``[smoke] rocmfp4_recipe = ...`` in config.ini).
    2. ``sha_after != sha_before`` for this Run (i.e. the ROCmFP4
       upstream actually moved and the staging step would have
       produced a new build).

    Args:
        recipe: Recipe name (e.g. ``"Qwen3.6-27B-ROCmFP4"``), or
            ``None`` / empty when the operator has not configured
            a rocmfp4 smoke.
        sha_before: ROCmFP4 upstream SHA before this Run.
        sha_after: ROCmFP4 upstream SHA after this Run's staging
            step. ``None`` when staging did not run.
        base_url: Base URL of the running lemonade server (e.g.
            ``http://localhost:13305``).

    Returns:
        A ``(SmokeResult, status)`` tuple. ``status`` is one of:

        - ``"skipped"`` -- the probe was not executed (recipe
          absent or SHAs match). The returned ``SmokeResult`` is
          a passing empty result.
        - ``"executed"`` -- the probe was executed. The returned
          ``SmokeResult`` reports pass/fail normally.
    """
    if not recipe:
        return (
            SmokeResult(passed=True, failures=[], duration_seconds=0.0),
            "skipped",
        )
    if sha_before is not None and sha_before == sha_after:
        return (
            SmokeResult(passed=True, failures=[], duration_seconds=0.0),
            "skipped",
        )
    # Fire the rocmfp4 smoke: POST /v1/chat/completions with the
    # recipe name. Use a minimal prompt; the runner only checks
    # the status code.
    test = SmokeTest(
        name=f"rocmfp4-{recipe}",
        method="POST",
        path="/v1/chat/completions",
        body={
            "model": recipe,
            "messages": [{"role": "user", "content": "ping"}],
            "max_tokens": 1,
        },
        expected_status=200,
        timeout_seconds=10.0,
    )
    result = run_tests([test], base_url)
    return (result, "executed")


__all__ = [
    "Method",
    "SmokeTest",
    "TestFailure",
    "SmokeResult",
    "load_tests",
    "run_tests",
    "run_rocmfp4_smoke_if_changed",
]
