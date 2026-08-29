"""Tests for the slice 012 ``lemonade-updater log`` subcommand.

The subcommand reads JSON-lines log files from a directory
(default ``logs/``) and prints the operator-facing summary line
written at the top of each log file. Operators can spot-check
recent runs without opening files.

Format of one summary line (one line, no JSON)::

    YYYY-MM-DD HH:MM:SS run_id=N outcome=<...> stage=<...> upstream=<...> image=<...> duration=<...>

Test strategy: write hand-built log files under ``tmp_path/logs/``,
then drive the CLI via ``CliRunner``.
"""

# ruff: noqa: E501 -- summary-line fixtures are canonical one-liners

from __future__ import annotations

from pathlib import Path

from click.testing import CliRunner

from lemonade_updater.cli import main


def _write_log(
    path: Path,
    *,
    summary: str,
    events: list[str] | None = None,
) -> None:
    """Write one run log: a single summary line + optional JSON events."""
    path.parent.mkdir(parents=True, exist_ok=True)
    lines: list[str] = [summary]
    if events:
        lines.extend(events)
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def test_log_subcommand_prints_summary_lines_in_reverse_chronological_order(
    tmp_path: Path,
) -> None:
    """The most recent log file (highest mtime) is printed first."""
    logs = tmp_path / "logs"
    older = logs / "run-1.log"
    newer = logs / "run-2.log"
    _write_log(
        older,
        summary="2026-06-19 09:00:00 run_id=1 outcome=success stage=- upstream=abc1234 image=def5678 duration=12s",  # noqa: E501
    )
    _write_log(
        newer,
        summary="2026-06-20 09:00:00 run_id=2 outcome=failed stage=gate_a upstream=fff9999 image=000aaaa duration=8s",  # noqa: E501
    )
    # Force deterministic ordering via mtime: older first, newer second.
    import time as _time

    _time.sleep(0.01)
    older.touch()  # older mtime
    _time.sleep(0.01)
    newer.touch()  # newer mtime

    runner = CliRunner()
    result = runner.invoke(
        main,
        ["--log-dir", str(logs), "log", "--limit", "5"],
    )
    assert result.exit_code == 0, result.output
    out = result.output
    # Both summary lines appear.
    assert "run_id=1" in out
    assert "run_id=2" in out
    # Newer (run_id=2) is printed first.
    assert out.index("run_id=2") < out.index("run_id=1"), (
        f"newer log should be printed first; got:\n{out}"
    )


def test_log_subcommand_respects_limit(tmp_path: Path) -> None:
    """``--limit`` caps how many summary lines are printed."""
    logs = tmp_path / "logs"
    for i in range(5):
        _write_log(
            logs / f"run-{i}.log",
            summary=f"2026-06-20 09:00:0{i} run_id={i} outcome=success stage=- upstream=abc image=def duration=1s",  # noqa: E501
        )
    runner = CliRunner()
    result = runner.invoke(main, ["--log-dir", str(logs), "log", "--limit", "2"])
    assert result.exit_code == 0, result.output
    # Only 2 summary lines printed (not 5).
    assert "run_id=" in result.output
    # Count occurrences of "run_id=" -- should be exactly 2.
    assert result.output.count("run_id=") == 2, f"expected 2 summary lines, got:\n{result.output}"


def test_log_subcommand_default_limit_is_10(tmp_path: Path) -> None:
    """Without ``--limit``, the subcommand defaults to 10."""
    logs = tmp_path / "logs"
    for i in range(15):
        _write_log(
            logs / f"run-{i}.log",
            summary=f"2026-06-20 09:00:00 run_id={i} outcome=success stage=- upstream=abc image=def duration=1s",  # noqa: E501
        )
    runner = CliRunner()
    result = runner.invoke(main, ["--log-dir", str(logs), "log"])
    assert result.exit_code == 0, result.output
    assert result.output.count("run_id=") == 10


def test_log_subcommand_no_logs_directory_prints_friendly_message(tmp_path: Path) -> None:
    """An empty (or absent) logs dir is not an error -- just an informational message."""
    runner = CliRunner()
    result = runner.invoke(
        main,
        ["--log-dir", str(tmp_path / "does-not-exist"), "log"],
    )
    assert result.exit_code == 0, result.output
    assert "no logs" in result.output.lower()
