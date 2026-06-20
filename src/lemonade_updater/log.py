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

_FIELD_RESERVED = {"ts", "level", "event"}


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
