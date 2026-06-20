"""Tests for the slice 012 operator-facing summary line.

The summary line is a single human-readable line written at the TOP
of each run log, before any JSON events. Format (one line, no JSON)::

    YYYY-MM-DD HH:MM:SS run_id=N outcome=<...> stage=<...> upstream=<...> image=<...> duration=<...>

Operators can grep a directory of logs without parsing JSON-lines.
"""

# ruff: noqa: E501 -- summary-line format is a canonical one-liner

from __future__ import annotations

from datetime import datetime

from lemonade_updater.log import format_summary_line


def test_format_summary_line_basic() -> None:
    """A successful run with all fields populated renders in canonical order."""
    line = format_summary_line(
        ts=datetime(2026, 6, 20, 9, 0, 0),
        run_id=42,
        outcome="success",
        stage="-",
        upstream="abc1234",
        image="def5678",
        duration_seconds=192,
    )
    assert line == (
        "2026-06-20 09:00:00 run_id=42 outcome=success stage=- "
        "upstream=abc1234 image=def5678 duration=192s"
    )


def test_format_summary_line_unknown_fields_render_as_dash() -> None:
    """Missing fields render as ``-`` so the format is stable."""
    line = format_summary_line(
        ts=datetime(2026, 6, 20, 9, 0, 0),
        run_id=1,
        outcome="failed",
        stage=None,
        upstream=None,
        image=None,
        duration_seconds=None,
    )
    assert line == (
        "2026-06-20 09:00:00 run_id=1 outcome=failed stage=- upstream=- image=- duration=-"
    )


def test_format_summary_line_does_not_start_with_brace() -> None:
    """The summary line is plain text, never JSON."""
    line = format_summary_line(
        ts=datetime(2026, 6, 20, 9, 0, 0),
        run_id=7,
        outcome="success",
        stage="-",
        upstream="abc",
        image="def",
        duration_seconds=12,
    )
    assert not line.startswith("{")
    assert "{" not in line
