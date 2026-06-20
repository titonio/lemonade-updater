"""Smoke-test runner tests (slice 010).

These tests exercise the :mod:`lemonade_updater.smoke` module against
a mocked HTTP server. We use Python's stdlib :mod:`http.server` for
the fake endpoints so the tests have no external dependencies.

Each test starts a real (loopback) HTTP server on an ephemeral port
and uses :func:`lemonade_updater.smoke.run_tests` to drive probes
against it. The :class:`SmokeResult` returned by the runner is
asserted on directly.
"""
