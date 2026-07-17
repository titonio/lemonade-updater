"""Live human-readable progress to stderr during ``run``.

Per ADR-030 (run-progress-channel-architecture), a separate module-level
singleton writes progress to stderr via ``rich`` so the buffered structured
JSON-lines stream on stdout stays untouched.  The emitter is a context
manager created in ``cli.run`` and torn down on exit.

Usage from the orchestrator::

    progress.step("Fetching upstream")
    # ... do work ...
    progress.ok("abc1234")

    progress.step("Rebasing", "onto abc1234")
    progress.substep("Resolving conflicts", "2 files")
    progress.ok("3 commits")

Leaf modules import ``progress`` and call ``substep`` or ``update`` on
their own (mirroring the ``log.emit`` pattern).

TTY detection: when stderr is not a TTY (pipe, redirect, cron), styling
is disabled and output is plain-text.
"""

from __future__ import annotations

import sys
import time
from contextlib import contextmanager
from typing import Any

from rich.console import Console
from rich.live import Live
from rich.table import Table
from rich.text import Text

_FALLBACK_LIVE = None

_console = Console(stderr=True, highlight=False)

# ---------------------------------------------------------------------------
# Module-level state (the singleton)
# ---------------------------------------------------------------------------

_current_step: str = ""
_current_spinner: str = ""
_step_start: float = 0.0
_is_tty: bool = sys.stderr.isatty()
_live: Live | None = None
_rendered: list[str] = []


def _render() -> Table:
    """Build the current display table."""
    grid = Table.grid(padding=(0, 1))
    for line in _rendered:
        grid.add_row(Text.from_markup(line))
    if _current_step:
        spinner_text = (
            f"[bold cyan]{_current_step}[/bold cyan]"
            f"{' ' + _current_spinner if _current_spinner else ' ...'}"
        )
        grid.add_row(Text.from_markup(spinner_text))
    return grid


def _refresh() -> None:
    """Update the live display if active."""
    if _live is not None:
        _live.update(_render())


def _emit_line(line: str) -> None:
    """Write a line to stderr, using live display when TTY.  No-op when stderr is not a TTY."""
    if not _is_tty:
        return
    if _live is not None:
        _rendered.append(line)
        _refresh()
    else:
        _console.print(line)


def _clear_current() -> None:
    """Stop showing the current in-progress step."""
    global _current_step, _current_spinner
    _current_step = ""
    _current_spinner = ""


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------


def header() -> None:
    """Print the header banner once at the start of a run."""
    _emit_line("[bold yellow]lemonade-updater[/bold yellow] [dim]v0.1.0[/dim]")
    _emit_line("")


def step(label: str, detail: str = "") -> None:
    """Start a new top-level pipeline step.

    If a previous step was active, it is committed to the display.
    """
    global _current_step, _step_start, _current_spinner
    if _current_step:
        _rendered.append(f"[dim]  {_current_step}[/dim]")
    _current_step = label
    _current_spinner = ""
    _step_start = time.monotonic()
    if detail:
        _rendered.append(f"[dim]     {detail}[/dim]")
    _refresh()


def ok(detail: str = "") -> None:
    """Mark the current step as successful."""
    global _current_step
    label = _current_step
    _clear_current()
    suffix = ""
    if detail:
        suffix = f" [dim]({detail})[/dim]"
    _emit_line(f"[green]✓[/green] {label}{suffix}")


def skipped(reason: str = "") -> None:
    """Mark the current step as skipped."""
    label = _current_step
    _clear_current()
    suffix = f" [dim]({reason})[/dim]" if reason else ""
    _emit_line(f"[yellow]○[/yellow] {label}{suffix}")


def fail(reason: str = "") -> None:
    """Mark the current step as failed."""
    label = _current_step
    _clear_current()
    suffix = f" [dim]({reason})[/dim]" if reason else ""
    _emit_line(f"[red]✗[/red] {label}{suffix}")


def substep(label: str, detail: str = "") -> None:
    """Emit a sub-step line under the current step."""
    text = f"  [dim]{label}[/dim]"
    if detail:
        text += f" [dim]({detail})[/dim]"
    _emit_line(text)


def update(detail: str) -> None:
    """Update the detail shown next to the current step."""
    global _current_spinner
    _current_spinner = f"[dim]{detail}[/dim]"
    _refresh()


def result(label: str, value: str, ok_: bool = True) -> None:
    """Emit a key=value result line.

    Args:
        label: What to call the result (e.g. "Image")
        value: The value (e.g. the image sha)
        ok_: Whether to use a green check or yellow bullet.
    """
    prefix = "[green]✓[/green]" if ok_ else "[yellow]○[/yellow]"
    _emit_line(f"{prefix} {label}: [bold]{value}[/bold]")


def newline() -> None:
    """Emit a blank line."""
    _emit_line("")


def detail(label: str) -> None:
    """Emit an indented detail line (for error messages, etc.)."""
    _emit_line(f"  [dim]⤷ {label}[/dim]")


# ---------------------------------------------------------------------------
# Lifecycle (context manager)
# ---------------------------------------------------------------------------


@contextmanager
def enter(*, tty: bool | None = None) -> Any:
    """Context manager that sets up and tears down progress rendering.

    Args:
        tty: Override TTY detection. ``None`` means auto-detect from
            ``sys.stderr.isatty()``. Set to ``False`` to force plain-text
            output (useful for testing or cron).

    Example::

        with progress.enter():
            progress.step("Fetching upstream")
            ...
            progress.ok("abc1234")
    """
    global _is_tty, _live, _rendered
    _is_tty = tty if tty is not None else sys.stderr.isatty()
    _rendered = []
    if _is_tty:
        _live = Live(_render(), console=_console, refresh_per_second=8, transient=False)
        _live.start()
    try:
        yield
    except Exception:
        if _current_step:
            fail("interrupted")
        raise
    finally:
        if _live is not None:
            _live.stop()
            _live = None
        _clear_current()
        _rendered.clear()
