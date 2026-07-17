"""Click CLI surface for lemonade-updater.

The CLI is the entry point used by cron and by manual operators. A Run
is a single execution of this CLI; all persistence lives in state.db.

Slice 004 wires three subcommands:

- ``run``       — fetch upstream, compare to the last successful
                  upstream SHA in state.db, exit 0 (recording a row).
                  If upstream is unchanged, emit
                  ``event=skipped reason=upstream_unchanged``.
- ``status``    — print the last 5 runs as a human-readable table.
- ``dry-run``   — same as ``run`` but stops after the upstream check
                  and never writes to state.db. ``--verbose`` also
                  prints what would happen on a real run.

Slice 006 extends ``dry-run`` with a non-destructive rebase conflict
probe: when upstream has moved, ``dry-run`` performs
``git rebase --merge --no-commit <upstream_sha>`` against the fork,
classifies the outcome, and immediately aborts the rebase so state is
unchanged. The result is reported as ``would_rebase=true/false`` and
``would_conflict=true/false`` fields on the ``event=dry_run`` payload.

Slice 012 adds two more subcommands:

- ``log``       — print the operator-facing summary line at the top of
                  the last N run log files in the ``log.dir`` directory
                  (default ``./logs/``, overridable with ``--log-dir``).
                  Operators can ``grep '^20'`` a directory of logs
                  without parsing JSON-lines.
- ``history``   — print a tabular view of runs from state.db with
                  ``--limit``, ``--outcome``, and ``--since`` filters.
                  Resolves the deferred PRD question about how the
                  operator surfaces auto-revert activity.
"""

from __future__ import annotations

import os
import subprocess
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import click

from lemonade_updater import __version__, git_ops, log, progress, state
from lemonade_updater.config import Config, ConfigError, load_config
from lemonade_updater.errors import LemonadeError
from lemonade_updater.workflow import run_workflow

# Defaults match the layout documented in the issue spec:
#   config.ini lives at the project root,
#   state.db lives in the cwd,
#   log files live in ./logs/.
DEFAULT_CONFIG_PATH = Path("./config.ini")
DEFAULT_DB_PATH = Path("./state.db")
DEFAULT_LOG_DIR = Path("./logs")
ENV_DB_OVERRIDE = "LEMONADE_UPDATER_DB"


def _resolve_db_path(ctx: click.Context) -> Path:
    """Return the database path for this invocation.

    Priority: ``--db-path`` flag > ``LEMONADE_UPDATER_DB`` env var > the
    ctx default (``./state.db``).
    """
    flag_value = ctx.obj.get("db_path") if ctx.obj else None
    if flag_value is not None:
        return Path(flag_value)
    env_value = os.environ.get(ENV_DB_OVERRIDE)
    if env_value:
        return Path(env_value)
    return DEFAULT_DB_PATH


def _resolve_config_path(ctx: click.Context) -> Path:
    """Return the config.ini path for this invocation."""
    flag_value = ctx.obj.get("config_path") if ctx.obj else None
    if flag_value is not None:
        return Path(flag_value)
    return DEFAULT_CONFIG_PATH


def _short_sha(sha: str | None) -> str:
    """Return the first 7 characters of ``sha`` or ``"-"`` for None/empty."""
    if not sha:
        return "-"
    return sha[:7]


def _format_runs_table(runs: list[dict[str, Any]]) -> str:
    """Render a list of run dicts as a fixed-width human-readable table.

    Columns: id, started_at, outcome, failure_stage, upstream_sha, image_sha,
    rocmfp4_sha. Plain text alignment — no external dep (per the issue spec).
    The rocmfp4_sha column is the ``rocmfp4_sha_after`` value (or
    ``rocmfp4_sha_before`` when ``after`` is NULL, e.g. a failed preflight
    run that never produced a new SHA) and is truncated to 7 chars to
    match the ``upstream_sha_after`` display rule.
    """
    headers = ("id", "started_at", "outcome", "stage", "upstream", "image", "rocmfp4")
    rows: list[tuple[str, ...]] = [headers]
    for run in runs:
        image_sha = run.get("image_sha_after") or run.get("image_sha_before") or "-"
        rocmfp4_sha = (
            run.get("rocmfp4_sha_after") or run.get("rocmfp4_sha_before") or "-"
        )
        rows.append(
            (
                str(run.get("id", "-")),
                str(run.get("started_at", "-")),
                str(run.get("outcome", "-")),
                str(run.get("failure_stage") or "-"),
                _short_sha(run.get("upstream_sha_after")),
                _short_sha(image_sha),
                _short_sha(rocmfp4_sha),
            )
        )

    widths = [max(len(row[i]) for row in rows) for i in range(len(headers))]
    lines: list[str] = []
    for idx, row in enumerate(rows):
        lines.append("  ".join(cell.ljust(widths[i]) for i, cell in enumerate(row)))
        if idx == 0:
            lines.append("  ".join("-" * widths[i] for i in range(len(headers))))
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# Click group + subcommands
# ---------------------------------------------------------------------------


@click.group()
@click.version_option(__version__, prog_name="lemonade-updater", message="%(prog)s %(version)s")
@click.option(
    "--config",
    "config_path",
    type=click.Path(dir_okay=False, path_type=Path),
    default=None,
    help="Path to config.ini (default: ./config.ini).",
)
@click.option(
    "--db-path",
    "db_path",
    type=click.Path(dir_okay=False, path_type=Path),
    default=None,
    help="Path to state.db (default: ./state.db or $LEMONADE_UPDATER_DB).",
)
@click.option(
    "--log-dir",
    "log_dir",
    type=click.Path(file_okay=False, path_type=Path),
    default=None,
    help="Directory for per-run log files (default: ./logs).",
)
@click.pass_context
def main(
    ctx: click.Context,
    config_path: Path | None,
    db_path: Path | None,
    log_dir: Path | None,
) -> None:
    """lemonade-updater keeps the Fork current with Upstream via LLM-assisted Rebase."""
    ctx.ensure_object(dict)
    ctx.obj["config_path"] = config_path
    ctx.obj["db_path"] = db_path
    ctx.obj["log_dir"] = log_dir


def _load_config_or_die(ctx: click.Context) -> Config:
    """Load config.ini; emit a structured error and exit 1 on failure."""
    cfg_path = _resolve_config_path(ctx)
    try:
        return load_config(cfg_path)
    except ConfigError as exc:
        log.emit("config_error", level="error", error=str(exc), path=str(cfg_path))
        raise click.exceptions.Exit(1) from exc


def _do_run(
    config: Config,
    db_path: Path,
    *,
    dry: bool,
    verbose: bool,
    run_log_path: Path | None = None,
) -> int:
    """Shared core of the ``run`` and ``dry-run`` subcommands.

    Steps:
        1. Fetch upstream.
        2. Look up the last successful upstream SHA in state.db.
        3. Compare; emit ``skipped`` (unchanged) or ``executed`` (moved).
        4. If not dry, hand off to the slice-008 workflow (rebase +
           resolve + Gate A + record).

    The optional ``run_log_path`` is forwarded to the orchestrator
    (slice 012) so a copy of the run log (operator summary line
    first, then JSON events) can be written to disk for the
    ``log`` subcommand to grep.
    """
    if dry:
        return _do_dry_run(config, db_path, verbose=verbose)
    # Real run: delegate to the slice-008 orchestrator.
    outcome = run_workflow(config, db_path, run_log_path=run_log_path)
    return outcome.exit_code


def _do_dry_run(config: Config, db_path: Path, *, verbose: bool) -> int:
    """Dry-run: probe rebase conflicts without mutating the fork."""
    started_at = datetime.now(UTC).isoformat()
    upstream_sha = git_ops.fetch_upstream(config.lemonade_repo_path, remote="origin", branch="main")

    last_successful = state.get_last_successful_upstream_sha(db_path)

    unchanged = last_successful is not None and last_successful == upstream_sha

    if unchanged:
        log.emit(
            "skipped",
            level="info",
            reason="upstream_unchanged",
            upstream_sha=upstream_sha,
            last_successful_sha=last_successful,
        )
        if verbose:
            click.echo("would run: nothing to do (upstream unchanged)")
        return 0

    # Upstream has moved (or no prior success). Compute would_rebase /
    # would_conflict by running a no-commit rebase probe.
    would_rebase = True
    would_conflict = False
    # Non-destructive probe: `git rebase --merge --no-commit <up>`,
    # classify, then always abort so the fork is unchanged.
    probe = subprocess.run(  # noqa: S603 -- controlled git call
        ["git", "rebase", "--merge", "--no-commit", upstream_sha],
        cwd=config.lemonade_repo_path,
        capture_output=True,
        text=True,
        check=False,
    )
    try:
        combined = (probe.stdout or "") + "\n" + (probe.stderr or "")
        if "CONFLICT (" in combined or "could not apply" in combined:
            would_conflict = True
        elif probe.returncode == 0:
            # Clean or fast-forward / up-to-date — read the message
            # to disambiguate, but the would_conflict signal is
            # already false. Stay defensive: only flip would_rebase
            # off if we explicitly see an "up to date" message.
            if "is up to date." in combined or "Already up to date." in combined:
                would_rebase = False
    finally:
        # Always abort so the fork's HEAD is unchanged.
        subprocess.run(  # noqa: S603 -- controlled git call
            ["git", "rebase", "--abort"],
            cwd=config.lemonade_repo_path,
            capture_output=True,
            text=True,
            check=False,
        )

    # Emit event=dry_run so log consumers can distinguish.
    log.emit(
        "dry_run",
        level="info",
        upstream_sha_before=last_successful or "-",
        upstream_sha_after=upstream_sha,
        would_rebase=would_rebase,
        would_conflict=would_conflict,
    )

    # Slice 017: emit a ``rocmfp4_smoke`` planning event. ``planned``
    # when the operator has configured a recipe (the run would fire
    # the rocmfp4-specific smoke after the default smoke); ``skipped``
    # otherwise. The actual SHA-delta gate is enforced by the smoke
    # runner at run time (see ``smoke.run_rocmfp4_smoke_if_changed``).
    if config.smoke.rocmfp4_recipe:
        log.emit(
            "rocmfp4_smoke",
            level="info",
            status="planned",
            recipe=config.smoke.rocmfp4_recipe,
            reason=(
                "recipe configured; will run after default smoke when "
                "rocmfp4_sha_after != rocmfp4_sha_before"
            ),
        )
    else:
        log.emit(
            "rocmfp4_smoke",
            level="info",
            status="skipped",
            recipe=None,
            reason="no [smoke] rocmfp4_recipe configured",
        )

    if verbose:
        click.echo(f"would rebase {config.lemonade_rebase_branch} onto {upstream_sha[:7]}")
        if would_conflict:
            click.echo("would conflict: rebase would pause with unresolved markers")
        click.echo("would run: cmake --build build  (host build, gate A)")
        click.echo(f"would run: docker build -t lemonade:{upstream_sha[:7]} .  (gate B)")
        click.echo("would run: docker compose up -d  (gate C)")

    _ = started_at  # placeholder for future use
    return 0


@main.command()
@click.pass_context
def run(ctx: click.Context) -> None:
    """Run the full agent workflow (slice 008: fetch + rebase + Gate A + record)."""
    config = _load_config_or_die(ctx)
    db_path = _resolve_db_path(ctx)
    log_dir = _resolve_log_dir(ctx)
    run_log_path = log_dir / f"run-{datetime.now(UTC).strftime('%Y%m%dT%H%M%S')}.log"
    try:
        with progress.enter():
            exit_code = _do_run(
                config, db_path, dry=False, verbose=False, run_log_path=run_log_path
            )
            if exit_code == 0:
                progress.newline()
                print(f"  Run log: {run_log_path}")
            else:
                progress.newline()
                print(f"  Failed. Run log: {run_log_path}")
    except LemonadeError as exc:
        log.emit("run_failed", level="error", error=str(exc))
        raise click.exceptions.Exit(1) from exc
    except KeyboardInterrupt:
        progress.fail("interrupted")
        progress.newline()
        raise click.exceptions.Exit(1) from None
    if exit_code != 0:
        raise click.exceptions.Exit(exit_code)


@main.command()
@click.option(
    "--verbose",
    is_flag=True,
    help="Print what would happen on a real run (rebase targets, build commands, etc.).",
)
@click.pass_context
def dry_run(ctx: click.Context, verbose: bool) -> None:
    """Plan the next run without making any state changes."""
    config = _load_config_or_die(ctx)
    db_path = _resolve_db_path(ctx)
    try:
        exit_code = _do_run(config, db_path, dry=True, verbose=verbose)
    except LemonadeError as exc:
        log.emit("dry_run_failed", level="error", error=str(exc))
        raise click.exceptions.Exit(1) from exc
    if exit_code != 0:
        raise click.exceptions.Exit(exit_code)


@main.command()
@click.pass_context
def status(ctx: click.Context) -> None:
    """Print the last 5 runs as a human-readable table."""
    db_path = _resolve_db_path(ctx)
    runs = state.list_recent_runs(db_path, limit=5)
    if not runs:
        click.echo("no runs recorded yet")
        return
    click.echo(_format_runs_table(runs))


# ---------------------------------------------------------------------------
# Slice 012: `log` and `history` subcommands
# ---------------------------------------------------------------------------


#: Default number of summary lines / runs printed by ``log`` / ``history``.
DEFAULT_HISTORY_LIMIT = 10

#: Outcome values accepted by ``--outcome`` on the ``history`` subcommand.
_HISTORY_OUTCOME_CHOICES = ("success", "failed", "aborted", "skipped")


def _resolve_log_dir(ctx: click.Context) -> Path:
    """Return the log directory for this invocation.

    Priority: ``--log-dir`` flag > the click-default ``./logs/``.
    """
    flag_value = ctx.obj.get("log_dir") if ctx.obj else None
    if flag_value is not None:
        return Path(flag_value)
    return DEFAULT_LOG_DIR


def _read_summary_line(path: Path) -> str | None:
    """Return the first non-empty line of ``path``, or None on error.

    The slice 012 contract is that the orchestrator writes the
    summary line as the first line of every run log. This reader
    does not validate the format -- it just returns the line.
    """
    try:
        with path.open("r", encoding="utf-8") as fh:
            for line in fh:
                stripped = line.rstrip("\n").rstrip("\r")
                if stripped:
                    return stripped
    except OSError:
        return None
    return None


@main.command(name="log")
@click.option(
    "--limit",
    "limit",
    type=int,
    default=DEFAULT_HISTORY_LIMIT,
    show_default=True,
    help="Maximum number of summary lines to print.",
)
@click.pass_context
def log_cmd(ctx: click.Context, limit: int) -> None:
    """Print the summary line from the most recent run logs.

    Reads every ``*.log`` file in the log directory, extracts the
    first non-empty line (the operator-facing summary written at
    the top of every run log by the orchestrator), and prints the
    most recent ``--limit`` of them, newest first. The log
    directory is the global ``--log-dir`` (default ``./logs``).
    """
    directory = _resolve_log_dir(ctx)
    if not directory.exists() or not directory.is_dir():
        click.echo(f"no logs found in {directory}")
        return
    # Collect (mtime, summary) pairs for every .log file.
    entries: list[tuple[float, str, Path]] = []
    for path in sorted(directory.glob("*.log")):
        if not path.is_file():
            continue
        summary = _read_summary_line(path)
        if summary is None:
            continue
        try:
            mtime = path.stat().st_mtime
        except OSError:
            mtime = 0.0
        entries.append((mtime, summary, path))
    if not entries:
        click.echo(f"no logs found in {directory}")
        return
    # Newest first.
    entries.sort(key=lambda e: e[0], reverse=True)
    for _mtime, summary, _path in entries[:limit]:
        click.echo(summary)


@main.command(name="history")
@click.option(
    "--limit",
    "limit",
    type=int,
    default=DEFAULT_HISTORY_LIMIT,
    show_default=True,
    help="Maximum number of runs to print.",
)
@click.option(
    "--outcome",
    "outcome",
    type=click.Choice(_HISTORY_OUTCOME_CHOICES, case_sensitive=False),
    default=None,
    help="Filter by outcome (success, failed, aborted, skipped).",
)
@click.option(
    "--since",
    "since",
    type=str,
    default=None,
    help="Only runs at or after this ISO date (YYYY-MM-DD).",
)
@click.pass_context
def history_cmd(
    ctx: click.Context,
    limit: int,
    outcome: str | None,
    since: str | None,
) -> None:
    """Print a tabular view of recent runs from state.db.

    The default is the 10 most recent runs. Filters narrow the
    query without dropping into SQL::

        lemonade-updater history --limit 30
        lemonade-updater history --outcome failed
        lemonade-updater history --since 2026-06-15
        lemonade-updater history --outcome failed --since 2026-06-15 --limit 5
    """
    db_path = _resolve_db_path(ctx)
    # Note: ``skipped`` is a runtime signal (event=skipped), not a
    # row outcome -- the state.db ``outcome`` column uses success /
    # failed / aborted. We still accept ``--outcome=skipped`` on the
    # CLI to keep the documented surface, but translate it to
    # OUTCOME_SUCCESS (a skipped run is a no-op success that did not
    # write a row, so the table simply shows the previous state).
    # For an honest table we just show the same set either way.
    rows = state.list_recent_runs(db_path, limit=limit, outcome=outcome, since=since)
    if not rows:
        click.echo("no runs match the given filters")
        return
    click.echo(_format_runs_table(rows))


if __name__ == "__main__":
    main()
