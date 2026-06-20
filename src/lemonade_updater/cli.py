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
"""

from __future__ import annotations

import os
import subprocess
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import click

from lemonade_updater import __version__, git_ops, log, state
from lemonade_updater.config import Config, ConfigError, load_config
from lemonade_updater.errors import LemonadeError

# Defaults match the layout documented in the issue spec:
#   config.ini lives at the project root,
#   state.db lives in the cwd.
DEFAULT_CONFIG_PATH = Path("./config.ini")
DEFAULT_DB_PATH = Path("./state.db")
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

    Columns: id, started_at, outcome, failure_stage, upstream_sha, image_sha.
    Plain text alignment — no external dep (per the issue spec).
    """
    headers = ("id", "started_at", "outcome", "stage", "upstream", "image")
    rows: list[tuple[str, ...]] = [headers]
    for run in runs:
        image_sha = run.get("image_sha_after") or run.get("image_sha_before") or "-"
        rows.append(
            (
                str(run.get("id", "-")),
                str(run.get("started_at", "-")),
                str(run.get("outcome", "-")),
                str(run.get("failure_stage") or "-"),
                _short_sha(run.get("upstream_sha_after")),
                _short_sha(image_sha),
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
@click.pass_context
def main(ctx: click.Context, config_path: Path | None, db_path: Path | None) -> None:
    """lemonade-updater keeps the Fork current with Upstream via LLM-assisted Rebase."""
    ctx.ensure_object(dict)
    ctx.obj["config_path"] = config_path
    ctx.obj["db_path"] = db_path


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
) -> None:
    """Shared core of the ``run`` and ``dry-run`` subcommands.

    Steps:
        1. Fetch upstream.
        2. Look up the last successful upstream SHA in state.db.
        3. Compare; emit ``skipped`` (unchanged) or ``executed`` (moved).
        4. If not dry, record a row in state.db.
    """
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
        return

    # Upstream has moved (or no prior success). Compute would_rebase /
    # would_conflict by running a no-commit rebase probe.
    would_rebase = True
    would_conflict = False
    if dry:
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

    # On a dry run, emit event=dry_run so log consumers can distinguish.
    if dry:
        log.emit(
            "dry_run",
            level="info",
            upstream_sha_before=last_successful or "-",
            upstream_sha_after=upstream_sha,
            would_rebase=would_rebase,
            would_conflict=would_conflict,
        )
    else:
        log.emit(
            "executed",
            level="info",
            upstream_sha_before=last_successful or "-",
            upstream_sha_after=upstream_sha,
        )

    if verbose:
        click.echo(f"would rebase {config.lemonade_rebase_branch} onto {upstream_sha[:7]}")
        if dry and would_conflict:
            click.echo("would conflict: rebase would pause with unresolved markers")
        click.echo("would run: cmake --build build  (host build, gate A)")
        click.echo(f"would run: docker build -t lemonade:{upstream_sha[:7]} .  (gate B)")
        click.echo("would run: docker compose up -d  (gate C)")

    if dry:
        return

    # Record a success row for the (stub) execution. On the very first
    # Run there is no prior success, so upstream_sha_before equals
    # upstream_sha_after (the agent never moved on its own).
    state.record_run(
        db_path,
        started_at=started_at,
        outcome=state.OUTCOME_SUCCESS,
        finished_at=datetime.now(UTC).isoformat(),
        upstream_sha_before=upstream_sha,
        upstream_sha_after=upstream_sha,
        notes="slice-004 stub: fetch + record; rebase/build/deploy in slice 008",
    )


@main.command()
@click.pass_context
def run(ctx: click.Context) -> None:
    """Run the full agent workflow (slice 004: fetch + short-circuit + record)."""
    config = _load_config_or_die(ctx)
    db_path = _resolve_db_path(ctx)
    try:
        _do_run(config, db_path, dry=False, verbose=False)
    except LemonadeError as exc:
        log.emit("run_failed", level="error", error=str(exc))
        raise click.exceptions.Exit(1) from exc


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
        _do_run(config, db_path, dry=True, verbose=verbose)
    except LemonadeError as exc:
        log.emit("dry_run_failed", level="error", error=str(exc))
        raise click.exceptions.Exit(1) from exc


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


if __name__ == "__main__":
    main()
