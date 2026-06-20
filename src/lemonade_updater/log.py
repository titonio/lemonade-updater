"""JSON-lines structured logger.

Each call to :func:`emit` writes a single JSON object to stdout with the
shape::

    {"ts": "<iso8601>", "level": "<level>", "event": "<event>", ...kwargs}

This format is consumed by the operator (or any log aggregator) line by
line. It is intentionally minimal: structured, parseable with
``json.loads``, and stable enough to grep.

The CLI and downstream slices call ``log.emit(event, **fields)`` at
notable Run boundaries (Rebase start, gate result, Rollback, etc.).
"""

from __future__ import annotations

import json
import sys
from datetime import UTC, datetime
from typing import Any

# Exposed (not just module-private) so :mod:`lemonade_updater.workflow`
# can build its capture-only emitter without reaching for a private
# attribute. The set is still immutable from callers' perspective.
FIELD_RESERVED = frozenset({"ts", "level", "event"})

# Backward-compat alias: older code (and tests) reach for the
# underscore-prefixed form. Keep both names in sync.
_FIELD_RESERVED = FIELD_RESERVED


def emit(event: str, *, level: str = "info", **fields: Any) -> None:
    """Emit one JSON-lines log record to stdout.

    Args:
        event: Short stable event name (e.g. ``"rebase_started"``,
            ``"gate_failed"``, ``"rollback_complete"``).
        level: Severity level. Defaults to ``"info"``.
        **fields: Arbitrary structured fields to attach to the record.
            These must not collide with the reserved fields ``ts``,
            ``level``, ``event``.
    """
    collision = _FIELD_RESERVED & fields.keys()
    if collision:
        raise ValueError(f"log.emit() received reserved field names as kwargs: {sorted(collision)}")

    record: dict[str, Any] = {
        "ts": datetime.now(UTC).isoformat(),
        "level": level,
        "event": event,
    }
    record.update(fields)

    sys.stdout.write(json.dumps(record, separators=(",", ":"), sort_keys=True) + "\n")
    sys.stdout.flush()


def format_summary_line(
    *,
    ts: datetime,
    run_id: int,
    outcome: str,
    stage: str | None,
    upstream: str | None,
    image: str | None,
    duration_seconds: int | float | None,
) -> str:
    """Build a single human-readable summary line for one Run.

    The format is::

        YYYY-MM-DD HH:MM:SS run_id=N outcome=<success|failed|aborted|skipped> \
stage=<stage|-> upstream=<short-sha|-> image=<short-sha|-> duration=<Xs|->

    Missing fields render as ``-`` so the format is always the same
    width. The line is plain text (never JSON) so an operator can
    ``grep '^20' logs/*.log`` over a directory of run logs without
    touching a JSON parser.

    Args:
        ts: Run timestamp. Naive datetimes are treated as UTC for
            formatting purposes (callers pass ``datetime.now(UTC)``
            so this is rarely relevant).
        run_id: ``runs.id`` of the row recorded in state.db. For
            runs that never wrote a row (e.g. a ``skipped`` short
            circuit), pass the value the caller is about to assign
            -- or 0 to mean "not yet recorded".
        outcome: One of ``"success"``, ``"failed"``, ``"aborted"``,
            ``"skipped"``. Anything else is rendered as-is.
        stage: Failure stage recorded in state.db, or ``None`` for
            successful / unknown / skipped runs.
        upstream: Short form (``[:7]``) of the upstream SHA, or
            ``None`` for unknown.
        image: Short form (``[:7]`` or image-id prefix) of the
            docker image SHA, or ``None`` for unknown.
        duration_seconds: Wall-clock duration of the run, in seconds.
            ``None`` for runs that haven't finished yet (or the
            short-circuit case).

    Returns:
        The single-line string ready to be written to the run log.
    """
    if ts.tzinfo is not None:
        # Render in the original timezone -- callers pass UTC.
        ts_str = ts.strftime("%Y-%m-%d %H:%M:%S")
    else:
        ts_str = ts.strftime("%Y-%m-%d %H:%M:%S")
    stage_s = stage if stage else "-"
    upstream_s = upstream if upstream else "-"
    image_s = image if image else "-"
    if duration_seconds is None:
        duration_s = "-"
    else:
        duration_s = f"{int(duration_seconds)}s"
    return (
        f"{ts_str} run_id={run_id} outcome={outcome} stage={stage_s} "
        f"upstream={upstream_s} image={image_s} duration={duration_s}"
    )


def emit_summary(
    *,
    run_id: int,
    outcome: str,
    stage: str | None,
    upstream: str | None,
    image: str | None,
    duration_seconds: int | float | None,
) -> None:
    """Write the operator-facing summary line to stdout.

    Convenience wrapper around :func:`format_summary_line` -- the
    orchestrator calls this at the START of every Run (before the
    first JSON event) so the first non-empty line of the run log is
    always the human-readable summary.

    Args:
        run_id: ``runs.id`` of the row, or 0 if not yet recorded.
        outcome: Run outcome (e.g. ``"success"``).
        stage: Failure stage, or ``None`` for success.
        upstream: Short upstream SHA, or ``None``.
        image: Short image SHA, or ``None``.
        duration_seconds: Run duration in seconds, or ``None`` for
            in-progress / skipped runs.
    """
    line = format_summary_line(
        ts=datetime.now(UTC),
        run_id=run_id,
        outcome=outcome,
        stage=stage,
        upstream=upstream,
        image=image,
        duration_seconds=duration_seconds,
    )
    sys.stdout.write(line + "\n")
    sys.stdout.flush()
