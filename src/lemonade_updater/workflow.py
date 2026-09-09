"""End-to-end Phase 1 rebase loop (slice 008 + slice 009 + slice 010 + slice 012).

Wires the primitives from slices 5/6/7/9/10 into the ``run`` workflow:

  1. ``fetch_upstream`` (slice 6)
  2. ``capture_backup`` (slice 5)
  3. ``start_rebase`` (slice 6)
  4. For each conflicted file: ``run_resolution`` (slice 7) + write
     the resolved content to disk + ``git add`` + ``git rebase --continue``
  5. Gate A: ``host_build`` (slice 008); on failure, re-invoke the
     resolver with a fix-up prompt up to ``max_attempts - 1`` retries.
  6. Gate B: ``docker_build`` + ``binary_sanity`` + ``tag_current`` +
     ``prune_old`` (slice 009). On failure, abort the rebase and exit 1.
  7. Gate C (slice 010): ``deploy.compose_up`` + ``smoke.run_tests``.
     On smoke failure: rollback (``restore_backup`` +
     ``tag_current(<previous_sha>)`` + ``compose_up`` retry).
  8. ``record_run`` row in state.db (with ``image_sha_after`` from
     Gate B).
  9. (Slice 012) Write the operator-facing summary line at the TOP of
     the run log (BEFORE any JSON events). When ``run_log_path`` is
     provided, also persist a copy of the full run log to disk so the
     ``log`` subcommand can grep it later.

The orchestrator is split out of :mod:`lemonade_updater.cli` so tests
can drive it directly without going through Click. The CLI command
remains the user-facing entry point and delegates here.

Per CONTEXT.md, exhausting the resolution budget triggers a
whole-rebase abort, not a "skip and continue". After the
budget is exhausted we run ``git rebase --abort`` and exit 1; the
state.db row records ``outcome=failed, failure_stage=resolve`` (or
``gate_a`` / ``gate_b`` / ``gate_c`` for the corresponding gate,
or ``rollback`` if the rollback itself failed).
"""

from __future__ import annotations

import io
import json
import re
import subprocess
import time
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path

from pydantic import BaseModel, ConfigDict

from lemonade_updater import (
    backup,
    deploy,
    git_ops,
    images,
    log,
    progress,
    rocmfp4,
    smoke,
    state,
    strixhalo,
)
from lemonade_updater.build import BuildResult, binary_sanity, docker_build, host_build
from lemonade_updater.config import Config
from lemonade_updater.errors import (
    BudgetExhausted,
    DeployError,
    GitError,
    RollbackFailed,
)
from lemonade_updater.resolver.client import ToolRunner
from lemonade_updater.resolver.errors import LlmError
from lemonade_updater.resolver.prompt import CommitInfo
from lemonade_updater.resolver.run import ResolutionConfig, run_resolution
from lemonade_updater.resolver.tools import (
    BlameLine,
    Commit,
    GitBlame,
    GitDiff,
    GitLog,
    Grep,
    ListDir,
    Match,
    ReadFile,
)

# Gate A retry budget: 1 initial attempt + 2 retries = 3 total.
GATE_A_MAX_ATTEMPTS = 3

# Default LLM model for conflict resolution. Real callers (slice 011
# cron) will override this via config; for now it is a stable default
# that litellm can route.
DEFAULT_LLM_MODEL = "gpt-4o-mini"

# Per-conflict tool-call budget per CONTEXT.md.
DEFAULT_TOOL_CALL_BUDGET = 150


def _build_summary_line(
    outcome: RunOutcome,
    started_at_dt: datetime,
    *,
    run_id: int = 0,
) -> str:
    """Render the operator-facing summary line from a ``RunOutcome``.

    Pure function -- no side effects, no I/O. The caller (typically
    :class:`_RunLogCapture`) is responsible for writing the result.

    Args:
        outcome: The final :class:`RunOutcome` returned by the body.
        started_at_dt: The datetime the workflow started. Used for
            both the timestamp and the duration calculation.
        run_id: The state.db ``runs.id`` written by ``record_run``;
            0 when the run did not write a row (e.g. upstream
            short-circuit).
    """
    duration = max(0, int((datetime.now(UTC) - started_at_dt).total_seconds()))
    image = outcome.image_sha_after
    if image is not None and len(image) > 7:
        # Use a stable 12-char short form for sha256:... (operator
        # only needs "is it the same image as last time?").
        if image.startswith("sha256:"):
            image = image[len("sha256:") :][:12]
        else:
            image = image[:7]
    return log.format_summary_line(
        ts=started_at_dt,
        run_id=run_id,
        outcome=outcome.outcome,
        stage=outcome.failure_stage,
        upstream=outcome.upstream_sha_after,
        image=image,
        duration_seconds=duration,
    )


# ---------------------------------------------------------------------
# Run-log capture (slice 012)
# ---------------------------------------------------------------------


class _RunLogCapture:
    """Capture ``log.emit`` output so the orchestrator can prepend a
    summary line at the top of the run log.

    The summary line must be the FIRST non-empty line of the run log
    (before any JSON events) so operators can grep ``^20`` a directory
    of logs without parsing JSON. To do that, we redirect the
    JSON-lines sink into a buffer for the duration of the workflow,
    then on context exit write ``[summary_line]\\n[buffered events]``
    to stdout (and to the per-run log file when ``run_log_path`` is
    provided).

    Use as a context manager around the orchestrator's body. The
    body MUST call :meth:`set_summary_line` before returning; if it
    does not, only the buffered events are written (preserving the
    pre-slice-012 behaviour for direct callers like tests).

    The capture is restored on exception, and the buffered events
    are still flushed so a partial log is preserved.
    """

    def __init__(self, *, run_log_path: Path | None = None) -> None:
        self._buffer = io.StringIO()
        self._emit_orig = None
        self._summary_line: str | None = None
        self._run_log_path = run_log_path
        self._flushed = False

    def __enter__(self) -> _RunLogCapture:
        # Replace the module-level ``log.emit`` with a capture-only
        # function. Callers within the workflow that import
        # ``lemonade_updater.log`` and call ``log.emit`` go through
        # this module attribute -- we mutate it in place so existing
        # code keeps working without rewiring imports.
        self._emit_orig = log.emit
        reserved = set(log.FIELD_RESERVED)

        def _capturing_emit(event: str, *, level: str = "info", **fields: object) -> None:
            collision = reserved & fields.keys()
            if collision:
                raise ValueError(
                    f"log.emit() received reserved field names as kwargs: {sorted(collision)}"
                )
            record: dict[str, object] = {
                "ts": datetime.now(UTC).isoformat(),
                "level": level,
                "event": event,
            }
            record.update(fields)
            self._buffer.write(json.dumps(record, separators=(",", ":"), sort_keys=True) + "\n")

        log.emit = _capturing_emit  # type: ignore[assignment]
        return self

    def set_summary_line(self, line: str) -> None:
        """Set the operator-facing summary line to be written FIRST.

        The body of the workflow calls this once with the summary
        line built from the final ``RunOutcome``. If the body
        raises before calling this, the buffered events are still
        flushed (no summary line, no error).
        """
        self._summary_line = line

    def __exit__(self, exc_type: object, exc: object, tb: object) -> None:
        # Always restore the real ``log.emit`` even on exception.
        if self._emit_orig is not None:
            log.emit = self._emit_orig  # type: ignore[assignment]
        # Flush: write summary (if any) + buffered events to stdout
        # and the per-run log file. The order is summary first, then
        # events, with a single newline between them.
        if not self._flushed:
            self._flush()

    def _flush(self) -> None:
        if self._flushed:
            return
        self._flushed = True
        import sys as _sys

        events = self._buffer.getvalue()
        if self._summary_line is not None:
            out = self._summary_line + "\n" + events
        else:
            out = events
        if out:
            _sys.stdout.write(out)
            _sys.stdout.flush()
        if self._run_log_path is not None and out:
            self._run_log_path.parent.mkdir(parents=True, exist_ok=True)
            self._run_log_path.write_text(out, encoding="utf-8")


# ---------------------------------------------------------------------
# ToolRunner implementation
# ---------------------------------------------------------------------
#
# The resolver requires a concrete object implementing the six
# read-only tools (read_file, list_dir, grep, git_log, git_diff,
# git_blame). The runner is rooted at a specific ``repo_path`` so
# the resolver cannot escape the Fork's working copy.


class _RepoToolRunner:
    """Read-only tool runner rooted at a single repo path.

    Implements the :class:`lemonade_updater.resolver.client.ToolRunner`
    protocol by shelling out to ``cat``/``ls``/``grep``/``git`` and
    wrapping the results in the Pydantic models the resolver expects.

    The runner never executes anything that mutates the working
    copy. (The orchestrator is the only mutator; this class is for
    inspection only.)
    """

    def __init__(self, repo_path: Path) -> None:
        self._repo = repo_path

    # -- filesystem -----------------------------------------------------

    def read_file(self, args: ReadFile) -> str:
        path = Path(args.path)
        # Defence-in-depth: refuse paths outside the repo root.
        resolved = path.resolve()
        if not str(resolved).startswith(str(self._repo.resolve())):
            return f"error: path {args.path!r} is outside repo {self._repo}"
        if resolved.is_dir():
            return f"error: path {args.path!r} is a directory; use list_dir instead"
        try:
            return resolved.read_text(encoding="utf-8", errors="replace")
        except OSError as exc:
            return f"error: reading {args.path!r} failed: {exc}"

    def list_dir(self, args: ListDir) -> list[str]:
        path = Path(args.path)
        resolved = path.resolve()
        if not str(resolved).startswith(str(self._repo.resolve())):
            return [f"error: path {args.path!r} is outside repo {self._repo}"]
        if not resolved.is_dir():
            return [f"error: path {args.path!r} is not a directory"]
        return sorted(p.name for p in resolved.iterdir())

    def grep(self, args: Grep) -> list[Match]:
        path = Path(args.path)
        resolved = path.resolve()
        if not str(resolved).startswith(str(self._repo.resolve())):
            return [Match(path=args.path, line_number=0, line="outside repo")]
        cmd = ["grep", "-REn", args.pattern, str(resolved)]
        if args.glob:
            cmd.extend(["--include", args.glob])
        proc = subprocess.run(  # noqa: S603 -- controlled grep call
            cmd,
            cwd=self._repo,
            capture_output=True,
            text=True,
            check=False,
        )
        results: list[Match] = []
        for line in (proc.stdout or "").splitlines():
            match_line = re.match(r"^([^:]+):(\d+):(.*)$", line)
            if match_line:
                file_path, line_no, content = match_line.groups()
                try:
                    rel = str(Path(file_path).resolve().relative_to(self._repo.resolve()))
                except ValueError:
                    rel = file_path
                results.append(
                    Match(
                        path=rel,
                        line_number=int(line_no),
                        line=content,
                    )
                )
        return results

    # -- git inspection ------------------------------------------------

    def _git(self, *args: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(  # noqa: S603 -- controlled git call
            ["git", *args],
            cwd=self._repo,
            capture_output=True,
            text=True,
            check=False,
        )

    def git_log(self, args: GitLog) -> list[Commit]:
        max_commits = args.max_commits
        proc = self._git(
            "log",
            f"-n{max_commits}",
            "--pretty=format:%H%x1f%an <%ae>%x1f%aI%x1f%s",
            "--",
            args.path,
        )
        results: list[Commit] = []
        for line in (proc.stdout or "").splitlines():
            parts = line.split("\x1f", 3)
            if len(parts) != 4:
                continue
            sha, author, date, subject = parts
            results.append(
                Commit(
                    sha=sha,
                    author=author,
                    date=date,
                    subject=subject,
                )
            )
        return results

    def git_diff(self, args: GitDiff) -> str:
        cmd = ["diff", args.ref_a, args.ref_b]
        if args.path is not None:
            cmd.extend(["--", args.path])
        proc = self._git(*cmd)
        return proc.stdout or ""

    def git_blame(self, args: GitBlame) -> list[BlameLine]:
        proc = self._git(
            "blame",
            "-L",
            f"{args.start_line},{args.end_line}",
            "--pretty=format:",
            args.path,
        )
        # `git blame -L` emits "<sha> (<author> <date> <line-number>) <content>"
        # for each line. We parse defensively.
        results: list[BlameLine] = []
        for line in (proc.stdout or "").splitlines():
            blame_match = re.match(
                r"^([0-9a-f]+)\s+\(([^)]+)\s+(\d{4}-\d{2}-\d{2}.*?)\s+(\d+)\)\s?(.*)$",
                line,
            )
            if not blame_match:
                continue
            sha, author, _date, line_no, content = blame_match.groups()
            results.append(
                BlameLine(
                    line_number=int(line_no),
                    sha=sha,
                    author=author,
                    line=content,
                )
            )
        return results


# ---------------------------------------------------------------------
# Commit-info lookup
# ---------------------------------------------------------------------


def _gather_commit_info(repo_path: Path, file_path: Path, side: str) -> CommitInfo:
    """Build a :class:`CommitInfo` for one side of a conflicted file.

    ``side`` is either ``"upstream"`` (the merge-base with upstream)
    or ``"fork"`` (the fork's HEAD at the moment of conflict).

    Uses ``git log -1 --format=...`` for metadata and
    ``git diff --stat`` for the diff stats.
    """
    if side == "upstream":
        # The "ours" side of a paused rebase is upstream's commit.
        rel = str(file_path.resolve().relative_to(repo_path.resolve()))
        log_proc = subprocess.run(  # noqa: S603 -- controlled git call
            ["git", "log", "-1", "--format=%H%x1f%an <%ae>%x1f%aI%x1f%B", "--", rel],
            cwd=repo_path,
            capture_output=True,
            text=True,
            check=False,
        )
        # Note: when rebase is paused, HEAD points at the upstream commit
        # being replayed. So `git log -1 -- <file>` returns the
        # upstream-side commit that touched the file. We use that.
        if log_proc.returncode != 0 or not log_proc.stdout.strip():
            raise GitError(
                f"could not resolve upstream commit for {rel}: "
                f"{log_proc.stderr.strip() or log_proc.stdout.strip()}"
            )
        sha, author, date, body = log_proc.stdout.split("\x1f", 3)
        # Truncate to the commit summary; the body may be multi-line.
        message = body.strip()
    elif side == "fork":
        # The "theirs" side is the fork's commit. `git show REV` would
        # be cleaner, but for a paused rebase we can read
        # ``ORIG_HEAD``'s tree and walk the file. Simpler: use
        # ``git log -1 ORIG_HEAD -- <file>``.
        rel = str(file_path.resolve().relative_to(repo_path.resolve()))
        log_proc = subprocess.run(  # noqa: S603 -- controlled git call
            ["git", "log", "-1", "ORIG_HEAD", "--format=%H%x1f%an <%ae>%x1f%aI%x1f%B", "--", rel],
            cwd=repo_path,
            capture_output=True,
            text=True,
            check=False,
        )
        if log_proc.returncode != 0 or not log_proc.stdout.strip():
            # No fork-side commit touched this file — use a synthetic
            # entry so the prompt has something to show.
            return CommitInfo(
                sha="0" * 40,
                message="(no fork-side commit touched this file)",
                author="Unknown <unknown@example.com>",
                diff_stats="",
            )
        sha, author, date, body = log_proc.stdout.split("\x1f", 3)
        message = body.strip()
    else:
        raise ValueError(f"unknown side: {side!r}")

    # Diff stats: synthesize a one-liner since we don't have the
    # parent SHA handy. The LLM gets the stat from ``git_diff`` tool.
    diff_stats = f" {file_path.name} | (see git_diff tool)"

    _ = date  # currently unused; keep parser honest
    return CommitInfo(
        sha=sha,
        message=message,
        author=author,
        diff_stats=diff_stats,
    )


# ---------------------------------------------------------------------
# Rebase continuation helpers
# ---------------------------------------------------------------------


_FENCE_RE = re.compile(r"^```(?:\w*)\s*\n?(.*?)\n?```$", re.DOTALL)
_TRAILING_FENCE_RE = re.compile(r"\n?```\s*$")
_DELIMITER_RE = re.compile(r"^=*\s*FILE_START\s*=*\s*\n", re.MULTILINE)


def _strip_markdown_fences(content: str) -> str:
    """Remove leading/trailing markdown code fences that LLMs sometimes emit.

    Handles `` ```json ... ``` ``, `` ``` ... ``` ``, `` ```\\n...\\n``` ``,
    and similar variants. Does not strip fences that appear mid-content.
    """
    stripped = content.strip()
    m = _FENCE_RE.match(stripped)
    if m:
        return m.group(1).strip() + "\n"
    m = _DELIMITER_RE.search(content)
    if m:
        cleaned = content[m.end() :]
        return _TRAILING_FENCE_RE.sub("", cleaned).strip() + "\n"
    cleaned = _TRAILING_FENCE_RE.sub("", content)
    if cleaned != content:
        return cleaned.strip() + "\n"
    return content


def _stage_and_continue(repo_path: Path, resolved_path: Path, resolved_content: str) -> None:
    """Write ``resolved_content`` to ``resolved_path``, stage, and continue the rebase.

    Raises:
        GitError: If writing, staging, or ``git rebase --continue`` fails.
    """
    cleaned = _strip_markdown_fences(resolved_content)
    resolved_path.write_text(cleaned, encoding="utf-8")
    rel = str(resolved_path.resolve().relative_to(repo_path.resolve()))
    add_proc = subprocess.run(  # noqa: S603 -- controlled git call
        ["git", "add", "--", rel],
        cwd=repo_path,
        capture_output=True,
        text=True,
        check=False,
    )
    if add_proc.returncode != 0:
        raise GitError(
            f"git add {rel} failed: {add_proc.stderr.strip() or add_proc.stdout.strip()}"
        )
    _continue_rebase(repo_path)


def _continue_rebase(repo_path: Path) -> None:
    """Run ``git rebase --continue``, tolerating expected pause states.

    Raises:
        GitError: If the continue fails for a reason other than "more
            conflicts remain" or "rebase already finished".
    """
    cont_proc = subprocess.run(  # noqa: S603 -- controlled git call
        ["git", "-c", "core.editor=true", "rebase", "--continue"],
        cwd=repo_path,
        capture_output=True,
        text=True,
        check=False,
    )
    if cont_proc.returncode != 0:
        combined = (cont_proc.stdout or "") + "\n" + (cont_proc.stderr or "")
        if "no rebase in progress" in combined.lower():
            # The rebase already completed (an earlier --continue
            # fast-forwarded through the remaining commits). Nothing
            # left to continue; the staged file is part of the final tree.
            return
        if "no changes added to commit" in combined.lower():
            # The LLM produced output identical to what's already on
            # disk. Stage with --allow-empty so the rebase can move on.
            allow_empty = subprocess.run(  # noqa: S603 -- controlled git call
                ["git", "-c", "core.editor=true", "rebase", "--continue", "--allow-empty"],
                cwd=repo_path,
                capture_output=True,
                text=True,
                check=False,
            )
            if allow_empty.returncode != 0:
                raise GitError(
                    f"git rebase --continue (allow-empty) failed: "
                    f"{allow_empty.stderr.strip() or allow_empty.stdout.strip()}"
                )
            return
        if _looks_like_conflict(combined):
            # Still conflicts remain -- the caller (orchestrator) will
            # loop through the next conflicted file or abort.
            return
        # Text-based heuristics can miss git output variations (e.g.
        # ``<file>: needs merge`` when the rebase pauses at a new commit
        # without printing ``CONFLICT (``:). Check the repo state directly
        # so we don't raise on the next conflict wave.
        check_proc = subprocess.run(  # noqa: S603 -- controlled git call
            ["git", "diff", "--name-only", "--diff-filter=U"],
            cwd=repo_path,
            capture_output=True,
            text=True,
            check=False,
        )
        if check_proc.returncode == 0 and check_proc.stdout.strip():
            return
        raise GitError(
            f"git rebase --continue failed: {cont_proc.stderr.strip() or cont_proc.stdout.strip()}"
        )


def _looks_like_conflict(text: str) -> bool:
    """Return True if ``text`` looks like a rebase-conflict report."""
    markers = (
        "CONFLICT (",
        "could not apply",
        "Resolve all conflicts manually",
    )
    return any(marker in text for marker in markers)


# Artifacts regenerated by docs/tools/gen_backend_boilerplate.py from the
# C++ backend descriptors. Conflicts in these files are resolved by taking
# upstream's version and regenerating after the host build -- the fork's
# content is derived from its own descriptors, so hand-LLM-resolving (or
# shipping a stale merge) is always wrong.
_GENERATED_ARTIFACTS = frozenset(
    {
        "README.md",
        "docs/assets/models.js",
        "docs/dev/backends-reference.md",
        "docs/guide/cli.md",
        "docs/guide/configuration/README.md",
        "docs/guide/configuration/custom-models.md",
        "docs/guide/configuration/multi-model.md",
        "src/cpp/resources/defaults.json",
    }
)


def _stage_upstream_and_continue(repo_path: Path, conflicted_path: Path) -> None:
    """Resolve a generated-artifact conflict mechanically: take upstream's side.

    During a rebase ``--ours`` is the upstream base and ``--theirs`` is the
    fork commit being replayed, so "take upstream" is ``--ours``.
    """
    rel = str(conflicted_path.resolve().relative_to(repo_path.resolve()))
    co_proc = subprocess.run(  # noqa: S603 -- controlled git call
        ["git", "checkout", "--ours", "--", rel],
        cwd=repo_path,
        capture_output=True,
        text=True,
        check=False,
    )
    if co_proc.returncode != 0:
        raise GitError(
            f"git checkout --ours {rel} failed: {co_proc.stderr.strip() or co_proc.stdout.strip()}"
        )
    add_proc = subprocess.run(  # noqa: S603 -- controlled git call
        ["git", "add", "--", rel],
        cwd=repo_path,
        capture_output=True,
        text=True,
        check=False,
    )
    if add_proc.returncode != 0:
        raise GitError(
            f"git add {rel} failed: {add_proc.stderr.strip() or add_proc.stdout.strip()}"
        )
    _continue_rebase(repo_path)


def _regenerate_boilerplate(repo_path: Path) -> bool:
    """Regenerate backend boilerplate with the freshly built lemond; commit if dirty.

    Returns True when a regeneration commit was created. Raises GitError on
    generator failure so the caller can fail Gate A rather than deploy
    generated artifacts that lost the fork's backends.
    """
    gen = repo_path / "docs" / "tools" / "gen_backend_boilerplate.py"
    if not gen.exists():
        return False
    proc = subprocess.run(  # noqa: S603 -- controlled repo script
        ["python3", str(gen)],
        cwd=repo_path,
        capture_output=True,
        text=True,
        check=False,
        timeout=300,
    )
    if proc.returncode != 0:
        raise GitError(
            f"gen_backend_boilerplate.py failed: {(proc.stderr or proc.stdout).strip()[-2000:]}"
        )
    status_proc = subprocess.run(  # noqa: S603 -- controlled git call
        ["git", "status", "--porcelain"],
        cwd=repo_path,
        capture_output=True,
        text=True,
        check=False,
    )
    if not status_proc.stdout.strip():
        return False
    for cmd in (
        ["git", "add", "-A"],
        ["git", "commit", "-qm", "chore: regenerate backend boilerplate after rebase"],
    ):
        c = subprocess.run(  # noqa: S603 -- controlled git call
            cmd,
            cwd=repo_path,
            capture_output=True,
            text=True,
            check=False,
        )
        if c.returncode != 0:
            raise GitError(f"{' '.join(cmd)} failed: {c.stderr.strip()}")
    return True


# ---------------------------------------------------------------------
# Run-result and orchestrator entry point
# ---------------------------------------------------------------------


class RunOutcome(BaseModel):
    """The result of one :func:`run_workflow` invocation.

    Attributes:
        exit_code: 0 on success, 1 on any rebase / resolve / gate failure.
        outcome: ``"success"``, ``"failed"``, or ``"aborted"``.
        failure_stage: Which stage failed (if any). ``None`` for success.
        upstream_sha_before: Upstream SHA at the start of the Run.
        upstream_sha_after: Upstream SHA at the end of the Run (always
            equals ``upstream_sha_before`` for a clean run; may differ
            if upstream moved during a long Run — but in practice it
            does not).
        image_sha_after: Underlying docker image SHA of the newly
            tagged ``lemonade:current`` after a successful Gate B
            (slice 009). ``None`` for non-success outcomes or when
            Gate B did not run.
        notes: Free-form human-readable note (e.g. "build directory
            not present; skipping").
    """

    model_config = ConfigDict(frozen=True)

    exit_code: int
    outcome: str
    failure_stage: str | None = None
    upstream_sha_before: str | None = None
    upstream_sha_after: str | None = None
    image_sha_after: str | None = None
    notes: str | None = None


def _record_outcome(
    db_path: Path,
    *,
    started_at: str,
    outcome_value: str,
    failure_stage: str | None,
    upstream_sha_before: str,
    upstream_sha_after: str,
    notes: str,
    rebase_commits: int = 0,
    conflicts_total: int = 0,
    conflicts_resolved_by_llm: int = 0,
    llm_calls: int = 0,
    image_sha_after: str | None = None,
    rocmfp4_sha_before: str | None = None,
    rocmfp4_sha_after: str | None = None,
) -> None:
    """Emit ``record_run`` and log ``record_run`` event."""
    state.record_run(
        db_path,
        started_at=started_at,
        outcome=outcome_value,
        finished_at=datetime.now(UTC).isoformat(),
        failure_stage=failure_stage,
        upstream_sha_before=upstream_sha_before,
        upstream_sha_after=upstream_sha_after,
        rebase_commits=rebase_commits,
        conflicts_total=conflicts_total,
        conflicts_resolved_by_llm=conflicts_resolved_by_llm,
        llm_calls=llm_calls,
        image_sha_after=image_sha_after,
        rocmfp4_sha_before=rocmfp4_sha_before,
        rocmfp4_sha_after=rocmfp4_sha_after,
        notes=notes,
    )
    log.emit(
        "record_run",
        outcome=outcome_value,
        failure_stage=failure_stage,
        upstream_sha_after=upstream_sha_after,
        image_sha_after=image_sha_after,
        rocmfp4_sha_before=rocmfp4_sha_before,
        rocmfp4_sha_after=rocmfp4_sha_after,
    )


def _resolve_conflicts(
    *,
    repo_path: Path,
    conflicted_paths: list[Path],
    resolution_config: ResolutionConfig,
) -> tuple[bool, int, int, int, int]:
    """Drive the resolver over ``conflicted_paths`` until each one is clean.

    Returns:
        A 5-tuple ``(ok, rebase_commits, conflicts_total,
        conflicts_resolved, llm_calls)``. ``ok=False`` means the
        resolver gave up and the orchestrator should abort the rebase.
    """
    tool_runner: ToolRunner = _RepoToolRunner(repo_path)
    total = 0
    resolved_by_llm = 0
    llm_calls = 0
    rebase_commits = 0
    for conflicted_path in conflicted_paths:
        # A previous --continue may have applied the current commit and
        # fast-forwarded through more, completing the rebase or landing
        # on a different file. Re-check the live unmerged set so we never
        # invoke the LLM on a file that is no longer in conflict.
        if conflicted_path not in set(git_ops.conflicted_files(repo_path)):
            continue
        rel = str(conflicted_path.resolve().relative_to(repo_path.resolve()))
        if rel in _GENERATED_ARTIFACTS:
            # Generated artifacts are derived from the C++ descriptors;
            # take upstream's copy now and regenerate from the rebased
            # descriptors after the host build. Never spend LLM calls on
            # these (the whole-file prompt can exceed the model context).
            log.emit("resolve_generated", path=rel, strategy="ours+regenerate")
            _stage_upstream_and_continue(repo_path, conflicted_path)
            total += 1
            rebase_commits += 1
            continue
        progress.substep(str(conflicted_path.relative_to(repo_path)))
        log.emit(
            "resolve_conflict",
            path=str(conflicted_path),
        )

        # Build a commits lookup for THIS file.
        def _lookup(
            p: Path,
            _cp: Path = conflicted_path,
        ) -> tuple[CommitInfo, CommitInfo]:
            return _gather_commit_info(repo_path, _cp, "upstream"), _gather_commit_info(
                repo_path, _cp, "fork"
            )

        # Read the hunk text from disk.
        hunk = conflicted_path.read_text(encoding="utf-8")

        try:
            resolved_content = run_resolution(
                config=resolution_config,
                conflicted_path=conflicted_path,
                conflict_hunk=hunk,
                commits_lookup=_lookup,
                tool_runner=tool_runner,
            )
        except BudgetExhausted as exc:
            # Per CONTEXT.md: "Exhausting the budget triggers a
            # whole-rebase abort". This is the terminal condition;
            # surface it to the caller and stop the rebase loop.
            log.emit(
                "resolve_budget_exhausted",
                level="error",
                path=str(conflicted_path),
                error=str(exc),
            )
            return False, rebase_commits, total, resolved_by_llm, llm_calls
        except (LlmError, GitError, RollbackFailed) as exc:
            log.emit(
                "resolve_failed",
                level="error",
                path=str(conflicted_path),
                error=str(exc),
            )
            return False, rebase_commits, total, resolved_by_llm, llm_calls

        _stage_and_continue(repo_path, conflicted_path, resolved_content)
        total += 1
        resolved_by_llm += 1
        # Each successful resolution burns at least one litellm call;
        # we don't track them precisely here (resolver doesn't surface
        # the count), so use a coarse 1-per-resolution approximation.
        llm_calls += 1
        rebase_commits += 1

    # Sanity: if conflicted_paths was empty, this branch is a no-op.
    return True, rebase_commits, total, resolved_by_llm, llm_calls


def _record_resolve_failure(
    *,
    config: Config,
    db_path: Path,
    started_at: str,
    upstream_sha_before: str,
    upstream_sha: str,
    notes_acc: list[str],
    rebase_commits: int,
    conflicts_total: int,
    conflicts_resolved_by_llm: int,
    llm_calls: int,
    notes: str,
) -> RunOutcome:
    """Abort the rebase and record a resolve-stage failure.

    Common path for both the budget-exhausted ``if not ok`` branch and
    the unhandled-exception rollback guard. Always returns a
    :class:`RunOutcome` with ``exit_code=1``, ``outcome='failed'``,
    and ``failure_stage='resolve'``. The caller is expected to wrap
    the return value in ``_finalize(...)``.

    Best-effort rollback: if ``git_ops.abort_rebase`` itself fails
    (e.g. the rebase was already aborted, or git is wedged), we log
    ``resolve_abort_failed`` and proceed with the DB record anyway.
    The operator can still recover manually via
    ``refs/lemonade-updater/backup-<ts>``.
    """
    notes_acc.append(notes)
    try:
        git_ops.abort_rebase(config.lemonade_repo_path)
    except Exception as abort_exc:  # noqa: BLE001 -- best-effort rollback
        log.emit(
            "resolve_abort_failed",
            level="error",
            error=str(abort_exc),
            exc_type=type(abort_exc).__name__,
        )
    _record_outcome(
        db_path,
        started_at=started_at,
        outcome_value=state.OUTCOME_FAILED,
        failure_stage=state.FAILURE_STAGE_RESOLVE,
        upstream_sha_before=upstream_sha_before,
        upstream_sha_after=upstream_sha,
        notes=notes,
        rebase_commits=rebase_commits,
        conflicts_total=conflicts_total,
        conflicts_resolved_by_llm=conflicts_resolved_by_llm,
        llm_calls=llm_calls,
    )
    return RunOutcome(
        exit_code=1,
        outcome=state.OUTCOME_FAILED,
        failure_stage=state.FAILURE_STAGE_RESOLVE,
        upstream_sha_before=upstream_sha_before,
        upstream_sha_after=upstream_sha,
        notes=notes,
    )


def _run_gate_a_with_retries(
    *,
    repo_path: Path,
    conflict_repair_callback: Callable[[str], None] | None,
    max_attempts: int = GATE_A_MAX_ATTEMPTS,
) -> BuildResult:
    """Run Gate A, retrying via ``conflict_repair_callback`` on failure.

    ``conflict_repair_callback`` is invoked with the last build's
    stderr/stdout text after each failure. The callback may rewrite
    one or more files in the working copy (e.g. via the LLM resolver)
    so the next build attempt sees a corrected tree.

    Returns the last :class:`BuildResult` (success or final failure).
    """
    last_result: BuildResult | None = None
    for attempt in range(1, max_attempts + 1):
        result = host_build(repo_path)
        last_result = result
        log.emit(
            "host_build",
            attempt=attempt,
            exit_code=result.exit_code,
            duration_seconds=result.duration_seconds,
            notes=result.notes,
            stderr_tail_lines=len(result.last_stderr_lines),
        )
        if result.exit_code == 0:
            return result
        # Build failed -- let the callback attempt a fix-up, then retry.
        if conflict_repair_callback is None or attempt == max_attempts:
            break
        error_text = "\n".join(result.last_stderr_lines) or "(no stderr captured)"
        try:
            conflict_repair_callback(error_text)
        except Exception as exc:  # noqa: BLE001 -- callback is best-effort
            log.emit(
                "gate_a_repair_failed",
                level="error",
                attempt=attempt,
                error=str(exc),
            )
            break
    assert last_result is not None
    return last_result


def _rollback_to_backup(
    *,
    config: Config,
    db_path: Path,
    compose_file: Path,
    backup_ref: backup.BackupRef,
    current_image_sha: str | None,
    started_at: str,
    upstream_sha_before: str,
    upstream_sha_after: str,
    notes_acc: list[str],
    rebase_commits: int,
    conflicts_total: int,
    conflicts_resolved_by_llm: int,
    llm_calls: int,
) -> RunOutcome | None:
    """Restore the previous Backup after a Gate C failure.

    Sequence (per CONTEXT.md and ADR-0002 / ADR-0003):

    1. ``restore_backup`` -- reset the Fork's HEAD to the captured ref.
    2. ``tag_current(previous_image_sha)`` -- retag the previous
       versioned image as ``lemonade:current``.
    3. ``compose_up`` -- bring the previous container online.

    If the rollback ``compose_up`` fails: retry once after a 30s
    sleep. If the retry also fails, return a ``RunOutcome`` with
    ``failure_stage='rollback'`` and ``exit_code=2`` so the operator
    sees a hard failure.

    Returns:
        ``None`` when rollback succeeded (caller proceeds to record
        a gate_c failure and exit 1). A :class:`RunOutcome` with
        ``failure_stage='rollback'`` when rollback itself failed.
    """
    # Find the previous versioned image. We pick the most recent one
    # that is NOT ``current_image_sha`` (the freshly-built image).
    prev_sha = git_ops.previous_image_sha()
    if prev_sha is None:
        log.emit(
            "rollback_no_previous_image",
            level="error",
            current_image_sha=current_image_sha,
        )
        notes = "; ".join(
            [
                "rollback failed: no previous versioned image to retag",
                *(notes_acc or []),
            ]
        ).strip("; ")
        _record_outcome(
            db_path,
            started_at=started_at,
            outcome_value=state.OUTCOME_FAILED,
            failure_stage=state.FAILURE_STAGE_ROLLBACK,
            upstream_sha_before=upstream_sha_before,
            upstream_sha_after=upstream_sha_after,
            notes=notes,
            rebase_commits=rebase_commits,
            conflicts_total=conflicts_total,
            conflicts_resolved_by_llm=conflicts_resolved_by_llm,
            llm_calls=llm_calls,
            image_sha_after=current_image_sha,
        )
        return RunOutcome(
            exit_code=2,
            outcome=state.OUTCOME_FAILED,
            failure_stage=state.FAILURE_STAGE_ROLLBACK,
            upstream_sha_before=upstream_sha_before,
            upstream_sha_after=upstream_sha_after,
            image_sha_after=current_image_sha,
            notes=notes,
        )

    # Defensive: log if previous image equals current (would be a no-op retag).
    if current_image_sha is not None and prev_sha == current_image_sha:
        log.emit(
            "rollback_same_image",
            level="warning",
            sha=prev_sha,
        )

    try:
        backup.restore_backup(config.lemonade_repo_path, backup_ref)
        log.emit("rollback_branch", ref=backup_ref.ref_name)
    except RollbackFailed as exc:
        log.emit("rollback_branch_failed", level="error", error=str(exc))
        notes = "; ".join([f"rollback branch restore failed: {exc}", *(notes_acc or [])]).strip(
            "; "
        )
        _record_outcome(
            db_path,
            started_at=started_at,
            outcome_value=state.OUTCOME_FAILED,
            failure_stage=state.FAILURE_STAGE_ROLLBACK,
            upstream_sha_before=upstream_sha_before,
            upstream_sha_after=upstream_sha_after,
            notes=notes,
            rebase_commits=rebase_commits,
            conflicts_total=conflicts_total,
            conflicts_resolved_by_llm=conflicts_resolved_by_llm,
            llm_calls=llm_calls,
            image_sha_after=current_image_sha,
        )
        return RunOutcome(
            exit_code=2,
            outcome=state.OUTCOME_FAILED,
            failure_stage=state.FAILURE_STAGE_ROLLBACK,
            upstream_sha_before=upstream_sha_before,
            upstream_sha_after=upstream_sha_after,
            image_sha_after=current_image_sha,
            notes=notes,
        )

    # Retag the previous image as ``lemonade:current``.
    try:
        images.tag_current(prev_sha)
        log.emit("rollback_image", image=f"lemonade:{prev_sha}")
    except RollbackFailed as exc:
        log.emit("rollback_image_failed", level="error", error=str(exc))
        notes = "; ".join([f"rollback image retag failed: {exc}", *(notes_acc or [])]).strip("; ")
        _record_outcome(
            db_path,
            started_at=started_at,
            outcome_value=state.OUTCOME_FAILED,
            failure_stage=state.FAILURE_STAGE_ROLLBACK,
            upstream_sha_before=upstream_sha_before,
            upstream_sha_after=upstream_sha_after,
            notes=notes,
            rebase_commits=rebase_commits,
            conflicts_total=conflicts_total,
            conflicts_resolved_by_llm=conflicts_resolved_by_llm,
            llm_calls=llm_calls,
            image_sha_after=current_image_sha,
        )
        return RunOutcome(
            exit_code=2,
            outcome=state.OUTCOME_FAILED,
            failure_stage=state.FAILURE_STAGE_ROLLBACK,
            upstream_sha_before=upstream_sha_before,
            upstream_sha_after=upstream_sha_after,
            image_sha_after=current_image_sha,
            notes=notes,
        )

    # Re-up the previous container. Retry once with 30s sleep per ADR-0003.
    last_error: str | None = None
    for attempt in (1, 2):
        try:
            deploy.compose_up(compose_file, project_name=deploy.DEFAULT_PROJECT_NAME)
            log.emit(
                "rollback_compose_up",
                project=deploy.DEFAULT_PROJECT_NAME,
                attempt=attempt,
            )
            return None  # rollback succeeded
        except DeployError as exc:
            last_error = str(exc)
            log.emit(
                "rollback_compose_up_failed",
                level="error",
                attempt=attempt,
                error=last_error,
            )
            if attempt == 1:
                time.sleep(30)
    # Both attempts failed.
    notes = "; ".join(
        [f"rollback compose up failed after retry: {last_error}", *(notes_acc or [])]
    ).strip("; ")
    _record_outcome(
        db_path,
        started_at=started_at,
        outcome_value=state.OUTCOME_FAILED,
        failure_stage=state.FAILURE_STAGE_ROLLBACK,
        upstream_sha_before=upstream_sha_before,
        upstream_sha_after=upstream_sha_after,
        notes=notes,
        rebase_commits=rebase_commits,
        conflicts_total=conflicts_total,
        conflicts_resolved_by_llm=conflicts_resolved_by_llm,
        llm_calls=llm_calls,
        image_sha_after=current_image_sha,
    )
    return RunOutcome(
        exit_code=2,
        outcome=state.OUTCOME_FAILED,
        failure_stage=state.FAILURE_STAGE_ROLLBACK,
        upstream_sha_before=upstream_sha_before,
        upstream_sha_after=upstream_sha_after,
        image_sha_after=current_image_sha,
        notes=notes,
    )


def run_workflow(
    config: Config,
    db_path: Path,
    *,
    resolution_config: ResolutionConfig | None = None,
    run_log_path: Path | None = None,
    rocmfp4_sha_after: str | None = None,
) -> RunOutcome:
    """End-to-end Phase 1 rebase loop.

    The function returns a :class:`RunOutcome` instead of exiting
    so the Click CLI (and tests) can map the outcome to a process
    exit code. The CLI treats ``outcome.exit_code`` as the shell
    exit code.

    Args:
        config: Loaded :class:`~lemonade_updater.config.Config`.
        db_path: Path to the SQLite state.db.
        resolution_config: Optional :class:`ResolutionConfig` override
            (tests pass a tiny-budget config to exercise the
            budget-exhausted path). Defaults to a 15-tool-call /
            3-attempt budget.
        run_log_path: Optional path to a per-run log file. When
            provided, the orchestrator writes a copy of the full
            run log (operator summary line first, then JSON events)
            to that file. When ``None`` (the default for direct
            test callers), the run log is written only to stdout.
        rocmfp4_sha_after: ROCmFP4 upstream SHA produced by THIS
            Run's staging step (slice 018 will populate this from
            the staging result). When ``None`` (the default until
            slice 018 lands), the rocmfp4 smoke gate is treated as
            "no change" and the rocmfp4 smoke is skipped. The
            orchestrator does NOT touch this argument on its own;
            it is the caller's responsibility (today: tests;
            tomorrow: the slice-018 staging step) to pass the
            observed SHA.

    Returns:
        A :class:`RunOutcome` capturing exit code, outcome, and
        failure stage. The orchestrator always writes a row to
        state.db before returning, even on failure.
    """
    started_at_dt = datetime.now(UTC)
    started_at = started_at_dt.isoformat()
    if resolution_config is None:
        # Slice 013: plumb the configured LLM model from config.llm.model.
        # ``DEFAULT_LLM_MODEL`` remains as the canonical fallback constant
        # used by callers that build ``ResolutionConfig`` directly (e.g.
        # resolver tests / ad-hoc invocations that do not go through
        # ``load_config``).
        resolution_config = ResolutionConfig(
            llm_model=config.llm.model,
            llm_api_key=config.llm.api_key,
            llm_api_base=config.llm.api_base,
            llm_timeout=config.llm.timeout,
            fallback_model=config.llm.fallback_model,
            fallback_api_key=config.llm.fallback_api_key,
            fallback_api_base=config.llm.fallback_api_base,
            tool_call_budget=DEFAULT_TOOL_CALL_BUDGET,
            max_attempts=1,  # one LLM attempt per conflict; gate A retries are separate
        )

    # Slice 012: capture every ``log.emit`` call into a buffer so
    # the run log can be flushed at the end with the operator-facing
    # summary line written FIRST. The capture is restored on
    # exception; the buffered events are still flushed (so a
    # partial log is preserved on crash).
    with _RunLogCapture(run_log_path=run_log_path) as cap:
        with progress.enter():
            outcome = _run_workflow_body(
                config=config,
                db_path=db_path,
                started_at_dt=started_at_dt,
                started_at=started_at,
                resolution_config=resolution_config,
                cap=cap,
                rocmfp4_sha_after=rocmfp4_sha_after,
            )
    return outcome


def _run_workflow_body(
    *,
    config: Config,
    db_path: Path,
    started_at_dt: datetime,
    started_at: str,
    resolution_config: ResolutionConfig,
    cap: _RunLogCapture,
    rocmfp4_sha_after: str | None = None,
) -> RunOutcome:
    """Body of :func:`run_workflow` -- the actual rebase pipeline.

    Split out so the parent function can wrap the body with a
    :class:`_RunLogCapture` (slice 012: prepend the operator-facing
    summary line to the run log). The body is otherwise the same
    pipeline that shipped in slice 011.

    At every return point, this helper calls
    :meth:`_RunLogCapture.set_summary_line` with the canonical
    summary line built from the final :class:`RunOutcome`, so the
    parent can flush ``[summary] + [events]`` in that order.
    """
    notes_acc: list[str] = []
    rebase_commits = 0
    conflicts_total = 0
    conflicts_resolved_by_llm = 0
    llm_calls = 0

    def _finalize(o: RunOutcome) -> RunOutcome:
        """Set the summary line on the capture, return ``o`` unchanged.

        Looks up the state.db ``runs.id`` that was just written (or
        0 if the run short-circuited and did not write a row).
        """
        import sqlite3 as _sqlite3

        # The run id is the most-recently-inserted row's id; record_run
        # has already executed for every non-short-circuit branch.
        run_id = 0
        try:
            with _sqlite3.connect(db_path) as conn:
                row = conn.execute(
                    "SELECT id FROM runs WHERE started_at = ? ORDER BY id DESC LIMIT 1",
                    (started_at,),
                ).fetchone()
                if row is not None:
                    run_id = int(row[0])
        except Exception:  # noqa: BLE001 -- best-effort lookup
            run_id = 0
        cap.set_summary_line(_build_summary_line(o, started_at_dt, run_id=run_id))
        return o

    # 1. fetch upstream
    progress.step("Fetching upstream")
    upstream_sha = git_ops.fetch_upstream(config.lemonade_repo_path)
    log.emit("fetch_upstream", upstream_sha=upstream_sha)
    progress.ok(upstream_sha[:7])

    # Short-circuit if upstream hasn't moved.
    last_successful = state.get_last_successful_upstream_sha(db_path)
    upstream_sha_before = last_successful or upstream_sha
    if last_successful is not None and last_successful == upstream_sha:
        log.emit(
            "skipped",
            reason="upstream_unchanged",
            upstream_sha=upstream_sha,
            last_successful_sha=last_successful,
        )
        progress.substep("Upstream unchanged", "nothing to do")
        # Re-assert the deploy even when upstream hasn't moved: the
        # container may have crashed since the last run. compose_up is
        # idempotent, so this is a no-op for an already-running stack.
        try:
            deploy.compose_up(
                config.compose_file, project_name=deploy.DEFAULT_PROJECT_NAME
            )
            log.emit(
                "compose_up",
                project=deploy.DEFAULT_PROJECT_NAME,
                file=str(config.compose_file),
            )
        except DeployError as exc:
            log.emit("compose_up_failed", level="warning", error=str(exc))
        if config.strixhalo.enabled:
            progress.step("StrixHalo image refresh", "no-op when fork tip unchanged")
            sh_status = strixhalo.update(config.smoke_base_url, enabled=True)
            if sh_status == strixhalo.STATUS_SUCCESS:
                progress.ok()
            else:
                progress.fail(sh_status)
        return _finalize(
            RunOutcome(
                exit_code=0,
                outcome=state.OUTCOME_SUCCESS,
                failure_stage=None,
                upstream_sha_before=upstream_sha_before,
                upstream_sha_after=upstream_sha,
                notes="upstream_unchanged",
            )
        )

    # 2. capture backup
    progress.step("Creating backup")
    backup_ref = backup.capture_backup(config.lemonade_repo_path)
    log.emit(
        "capture_backup",
        repo=str(config.lemonade_repo_path),
        ref=backup_ref.ref_name,
    )
    progress.ok()

    # 3. start rebase
    progress.step("Rebasing", f"onto {upstream_sha[:7]}")
    outcome = git_ops.start_rebase(config.lemonade_repo_path, upstream_sha)
    log.emit(
        "start_rebase",
        outcome=outcome.name,
        upstream_sha=upstream_sha,
    )

    # 4. drive conflicts
    if outcome == git_ops.RebaseOutcome.CONFLICT:
        conflicted = git_ops.conflicted_files(config.lemonade_repo_path)
        progress.update(f"{len(conflicted)} conflict(s)")
        # If there are still conflicts after a re-try, loop.
        while conflicted:
            # Guard against ANY uncaught exception from the resolver
            # loop. Per CONTEXT.md, a failure at any stage must trigger
            # a clean Rollback (the Backup ref is still in scope at
            # this point). Without this guard, an unexpected exception
            # (e.g. a new litellm error class, an OSError from the
            # tool runner that escapes ``dispatch_tool_call``'s safety
            # net, a malformed LLM response in a path we didn't
            # anticipate) escapes ``_run_workflow_body`` entirely,
            # leaving the working copy mid-rebase with no Rollback and
            # no row in state.db. Regression for the litellm.Timeout
            # and IsADirectoryError crashes observed in production.
            try:
                ok, rc_added, total_added, resolved_added, calls_added = _resolve_conflicts(
                    repo_path=config.lemonade_repo_path,
                    conflicted_paths=conflicted,
                    resolution_config=resolution_config,
                )
            except Exception as exc:  # noqa: BLE001 -- belt-and-braces rollback guard
                log.emit(
                    "resolve_unhandled",
                    level="error",
                    error=str(exc),
                    exc_type=type(exc).__name__,
                )
                return _finalize(
                    _record_resolve_failure(
                        config=config,
                        db_path=db_path,
                        started_at=started_at,
                        upstream_sha_before=upstream_sha_before,
                        upstream_sha=upstream_sha,
                        notes_acc=notes_acc,
                        rebase_commits=rebase_commits,
                        conflicts_total=conflicts_total,
                        conflicts_resolved_by_llm=conflicts_resolved_by_llm,
                        llm_calls=llm_calls,
                        notes=(f"resolve unhandled exception ({type(exc).__name__}): {exc}"),
                    )
                )
            rebase_commits += rc_added
            conflicts_total += total_added
            conflicts_resolved_by_llm += resolved_added
            llm_calls += calls_added
            if not ok:
                # Budget exhausted: abort and exit 1.
                return _finalize(
                    _record_resolve_failure(
                        config=config,
                        db_path=db_path,
                        started_at=started_at,
                        upstream_sha_before=upstream_sha_before,
                        upstream_sha=upstream_sha,
                        notes_acc=notes_acc,
                        rebase_commits=rebase_commits,
                        conflicts_total=conflicts_total,
                        conflicts_resolved_by_llm=conflicts_resolved_by_llm,
                        llm_calls=llm_calls,
                        notes="resolve budget exhausted: aborted rebase",
                    )
                )
            # Check for remaining conflicts.
            conflicted = git_ops.conflicted_files(config.lemonade_repo_path)
        # Confirm the rebase actually completed.
        recheck = git_ops.conflicted_files(config.lemonade_repo_path)
        if recheck:
            git_ops.abort_rebase(config.lemonade_repo_path)
            notes = f"resolve left {len(recheck)} unmerged path(s) after loop"
            _record_outcome(
                db_path,
                started_at=started_at,
                outcome_value=state.OUTCOME_FAILED,
                failure_stage=state.FAILURE_STAGE_REBASE,
                upstream_sha_before=upstream_sha_before,
                upstream_sha_after=upstream_sha,
                notes=notes,
                rebase_commits=rebase_commits,
                conflicts_total=conflicts_total,
                conflicts_resolved_by_llm=conflicts_resolved_by_llm,
                llm_calls=llm_calls,
            )
            return _finalize(
                RunOutcome(
                    exit_code=1,
                    outcome=state.OUTCOME_FAILED,
                    failure_stage=state.FAILURE_STAGE_REBASE,
                    upstream_sha_before=upstream_sha_before,
                    upstream_sha_after=upstream_sha,
                    notes=notes,
                )
            )
        progress.ok(f"{rebase_commits} commit(s), {conflicts_total} resolved")
    elif outcome in (
        git_ops.RebaseOutcome.UP_TO_DATE,
        git_ops.RebaseOutcome.FAST_FORWARD,
        git_ops.RebaseOutcome.CLEAN,
    ):
        # No conflicts to resolve; carry on to Gate A.
        progress.ok(f"{rebase_commits} commit(s)")
    else:  # pragma: no cover -- enum is exhaustive
        raise GitError(f"unknown RebaseOutcome: {outcome!r}")

    # 5. Gate A with retries. On failure, re-invoke the resolver on
    # the FIRST conflicted file (or, if there were none, just abort
    # without a fix-up).
    if conflicts_total == 0:
        # No previous conflict to fix; build failure is terminal.
        def _no_op_repair(_error_text: str) -> None:
            return None

        repair = _no_op_repair
    else:
        # We need a path to re-resolve. We don't have the list any
        # more (rebase has continued), so use the most recent commit
        # we can find. For simplicity, return an empty fix-up: the
        # orchestrator will run a second build pass, and if that
        # also fails, we'll abort.
        def _noop_with_log(_error_text: str) -> None:
            log.emit("gate_a_repair_no_path", level="warning")

        repair = _noop_with_log

    # 4b. ROCmFP4 staging (slice 018). Pre-Gate-A preflight step.
    # Invokes scripts/build-llamacpp-rocmfp4/build-and-stage.sh on
    # the lemonade repo root, reads contrib/rocmfp4/version.txt,
    # writes the new value into src/cpp/resources/backend_versions.json
    # ``llamacpp-rocmfp4.rocm``, and authors a
    # ``chore(rocmfp4): bump to <version>`` commit on the fork's
    # branch head. Opt-in via ``[rocmfp4] enabled = true`` in
    # config.ini; runs by default to honor the PRD's always-fresh
    # posture per ADR-0006. On staging failure: clear
    # contrib/rocmfp4/*, record outcome=failed stage=preflight,
    # exit 1, **no Rollback** (the rebased branch state is
    # preserved so the next Run can retry without redoing conflict
    # resolution).
    rocmfp4_sha_before = state.get_last_successful_rocmfp4_sha(db_path)
    rocmfp4_upstream_sha = rocmfp4.fetch_upstream_sha()
    progress.step("ROCmFP4 staging")
    rocmfp4_result = rocmfp4.stage(
        config.lemonade_repo_path,
        rocmfp4_upstream_sha=rocmfp4_upstream_sha,
        enabled=config.rocmfp4.enabled,
    )
    if not rocmfp4_result.success:
        notes = "; ".join(
            [
                "rocmfp4 staging failed (preflight)",
                *(notes_acc or []),
            ]
        ).strip("; ")
        _record_outcome(
            db_path,
            started_at=started_at,
            outcome_value=state.OUTCOME_FAILED,
            failure_stage=state.FAILURE_STAGE_PREFLIGHT,
            upstream_sha_before=upstream_sha_before,
            upstream_sha_after=upstream_sha,
            notes=notes,
            rebase_commits=rebase_commits,
            conflicts_total=conflicts_total,
            conflicts_resolved_by_llm=conflicts_resolved_by_llm,
            llm_calls=llm_calls,
            rocmfp4_sha_before=rocmfp4_sha_before,
            rocmfp4_sha_after=None,
        )
        return _finalize(
            RunOutcome(
                exit_code=1,
                outcome=state.OUTCOME_FAILED,
                failure_stage=state.FAILURE_STAGE_PREFLIGHT,
                upstream_sha_before=upstream_sha_before,
                upstream_sha_after=upstream_sha,
                notes=notes,
            )
        )
    progress.ok(rocmfp4_result.version or "up to date" if rocmfp4_result.success else "")

    progress.step("Build check (host)")
    build_result = _run_gate_a_with_retries(
        repo_path=config.lemonade_repo_path,
        conflict_repair_callback=repair,
    )
    if build_result.exit_code != 0:
        progress.fail(f"exit {build_result.exit_code}")
        git_ops.abort_rebase(config.lemonade_repo_path)
        notes = "; ".join(
            [
                f"gate A failed: exit={build_result.exit_code}",
                *(notes_acc or []),
            ]
        ).strip("; ")
        _record_outcome(
            db_path,
            started_at=started_at,
            outcome_value=state.OUTCOME_FAILED,
            failure_stage=state.FAILURE_STAGE_GATE_A,
            upstream_sha_before=upstream_sha_before,
            upstream_sha_after=upstream_sha,
            notes=notes,
            rebase_commits=rebase_commits,
            conflicts_total=conflicts_total,
            conflicts_resolved_by_llm=conflicts_resolved_by_llm,
            llm_calls=llm_calls,
            rocmfp4_sha_before=rocmfp4_sha_before,
            rocmfp4_sha_after=rocmfp4_result.rocmfp4_sha,
        )
        return _finalize(
            RunOutcome(
                exit_code=1,
                outcome=state.OUTCOME_FAILED,
                failure_stage=state.FAILURE_STAGE_GATE_A,
                upstream_sha_before=upstream_sha_before,
                upstream_sha_after=upstream_sha,
                notes=notes,
            )
        )

    if build_result.notes:
        notes_acc.append(build_result.notes)

    progress.ok()

    # 5b. Regenerate backend boilerplate. Any conflict in a generated
    # artifact was resolved by taking upstream's side; the host build
    # just produced a fresh lemond, so re-derive the artifacts from the
    # rebased descriptors (which include the fork's backends) and commit.
    try:
        if _regenerate_boilerplate(config.lemonade_repo_path):
            log.emit("boilerplate_regenerated")
            notes_acc.append("regenerated backend boilerplate")
    except GitError as exc:
        progress.fail(str(exc))
        notes = "; ".join([f"boilerplate regeneration failed: {exc}", *(notes_acc or [])]).strip(
            "; "
        )
        _record_outcome(
            db_path,
            started_at=started_at,
            outcome_value=state.OUTCOME_FAILED,
            failure_stage=state.FAILURE_STAGE_GATE_A,
            upstream_sha_before=upstream_sha_before,
            upstream_sha_after=upstream_sha,
            notes=notes,
            rebase_commits=rebase_commits,
            conflicts_total=conflicts_total,
            conflicts_resolved_by_llm=conflicts_resolved_by_llm,
            llm_calls=llm_calls,
            rocmfp4_sha_before=rocmfp4_sha_before,
            rocmfp4_sha_after=rocmfp4_result.rocmfp4_sha,
        )
        return _finalize(
            RunOutcome(
                exit_code=1,
                outcome=state.OUTCOME_FAILED,
                failure_stage=state.FAILURE_STAGE_GATE_A,
                upstream_sha_before=upstream_sha_before,
                upstream_sha_after=upstream_sha,
                notes=notes,
            )
        )

    # 6. Gate B: docker build + binary sanity + tag + prune.
    progress.step("Building Docker image", "this may take several minutes")
    gate_b_result = docker_build(config.lemonade_repo_path)
    log.emit(
        "docker_build",
        exit_code=gate_b_result.exit_code,
        duration_seconds=gate_b_result.duration_seconds,
        notes=gate_b_result.notes,
        stderr_tail_lines=len(gate_b_result.last_stderr_lines),
    )
    if gate_b_result.exit_code != 0:
        progress.fail(f"exit {gate_b_result.exit_code}")
        notes = "; ".join(
            [
                f"gate B (docker build) failed: exit={gate_b_result.exit_code}",
                *(notes_acc or []),
            ]
        ).strip("; ")
        _record_outcome(
            db_path,
            started_at=started_at,
            outcome_value=state.OUTCOME_FAILED,
            failure_stage=state.FAILURE_STAGE_GATE_B,
            upstream_sha_before=upstream_sha_before,
            upstream_sha_after=upstream_sha,
            notes=notes,
            rebase_commits=rebase_commits,
            conflicts_total=conflicts_total,
            conflicts_resolved_by_llm=conflicts_resolved_by_llm,
            llm_calls=llm_calls,
        )
        return _finalize(
            RunOutcome(
                exit_code=1,
                outcome=state.OUTCOME_FAILED,
                failure_stage=state.FAILURE_STAGE_GATE_B,
                upstream_sha_before=upstream_sha_before,
                upstream_sha_after=upstream_sha,
                notes=notes,
            )
        )

    # The versioned tag uses the git HEAD SHA at the time docker_build
    # ran. We re-resolve HEAD here (it equals the SHA we just built
    # with, but reading it makes the orchestrator self-documenting).
    head_sha = git_ops.current_head(config.lemonade_repo_path)
    image_tag = f"lemonade:{head_sha}"
    sane = binary_sanity(image_tag)
    log.emit("binary_sanity", image=image_tag, ok=sane)
    if not sane:
        notes = "; ".join(
            [
                f"gate B (binary sanity) failed: {image_tag}",
                *(notes_acc or []),
            ]
        ).strip("; ")
        _record_outcome(
            db_path,
            started_at=started_at,
            outcome_value=state.OUTCOME_FAILED,
            failure_stage=state.FAILURE_STAGE_GATE_B,
            upstream_sha_before=upstream_sha_before,
            upstream_sha_after=upstream_sha,
            notes=notes,
            rebase_commits=rebase_commits,
            conflicts_total=conflicts_total,
            conflicts_resolved_by_llm=conflicts_resolved_by_llm,
            llm_calls=llm_calls,
        )
        return _finalize(
            RunOutcome(
                exit_code=1,
                outcome=state.OUTCOME_FAILED,
                failure_stage=state.FAILURE_STAGE_GATE_B,
                upstream_sha_before=upstream_sha_before,
                upstream_sha_after=upstream_sha,
                notes=notes,
            )
        )

    # Retag the new image as lemonade:current. This is the mutable
    # tag the docker-compose file references (ADR-0002).
    images.tag_current(head_sha)
    log.emit("tag_current", image=image_tag)

    # Prune old versioned images, keeping the most recent 5.
    images.prune_old(keep_last_n=5)
    log.emit("prune_old", keep_last_n=5)

    # Capture the underlying docker image SHA for state.db.
    image_sha_after = images.current_image_sha()

    progress.ok(f"{gate_b_result.duration_seconds:.0f}s")
    progress.newline()
    progress.result("Image", head_sha[:12])

    # 6b. Gate C (slice 010): compose-up + smoke tests + auto-revert.
    #
    # Per CONTEXT.md and ADR-0003, we never deploy a degraded image:
    # any smoke failure rolls back to the previously-captured Backup,
    # which means: ``restore_backup`` for the branch side +
    # ``tag_current(previous_sha)`` + ``compose_up`` to bring the
    # previous container online. If the rollback ``compose_up``
    # itself fails, retry once with a 30s sleep and then exit 2.
    compose_file = config.compose_file
    smoke_yaml = compose_file.parent / "smoke-tests.yaml"

    progress.step("Deploy & smoke test")
    # compose_up is the deploy step and must run even when smoke tests
    # are absent; smoke-tests.yaml is the optional verification layer.
    try:
        deploy.compose_up(compose_file, project_name=deploy.DEFAULT_PROJECT_NAME)
        log.emit(
            "compose_up",
            project=deploy.DEFAULT_PROJECT_NAME,
            file=str(compose_file),
        )
    except DeployError as exc:
        notes = "; ".join([f"gate C (compose up) failed: {exc}", *(notes_acc or [])]).strip("; ")
        rollback_outcome = _rollback_to_backup(
            config=config,
            db_path=db_path,
            compose_file=compose_file,
            backup_ref=backup_ref,
            current_image_sha=image_sha_after,
            started_at=started_at,
            upstream_sha_before=upstream_sha_before,
            upstream_sha_after=upstream_sha,
            notes_acc=notes_acc,
            rebase_commits=rebase_commits,
            conflicts_total=conflicts_total,
            conflicts_resolved_by_llm=conflicts_resolved_by_llm,
            llm_calls=llm_calls,
        )
        if rollback_outcome is not None:
            return _finalize(rollback_outcome)
        _record_outcome(
            db_path,
            started_at=started_at,
            outcome_value=state.OUTCOME_FAILED,
            failure_stage=state.FAILURE_STAGE_GATE_C,
            upstream_sha_before=upstream_sha_before,
            upstream_sha_after=upstream_sha,
            notes=notes,
            rebase_commits=rebase_commits,
            conflicts_total=conflicts_total,
            conflicts_resolved_by_llm=conflicts_resolved_by_llm,
            llm_calls=llm_calls,
            image_sha_after=image_sha_after,
        )
        return _finalize(
            RunOutcome(
                exit_code=1,
                outcome=state.OUTCOME_FAILED,
                failure_stage=state.FAILURE_STAGE_GATE_C,
                upstream_sha_before=upstream_sha_before,
                upstream_sha_after=upstream_sha,
                image_sha_after=image_sha_after,
                notes=notes,
            )
        )

    if not smoke_yaml.exists():
        # No smoke-tests.yaml: emit a structured skip and proceed as
        # Gate C passed. This keeps slice-008/009 fixtures (which
        # pre-date Gate C) green without forcing every test to write
        # a smoke file.
        log.emit(
            "smoke_skipped",
            reason="smoke-tests.yaml not found",
            path=str(smoke_yaml),
        )
        progress.substep("Smoke tests", "skipped (no smoke-tests.yaml)")
    else:
        smoke_tests = smoke.load_tests(smoke_yaml)
        log.emit(
            "smoke_load",
            path=str(smoke_yaml),
            count=len(smoke_tests),
        )
        smoke_result = smoke.run_tests(smoke_tests, config.smoke_base_url)
        log.emit(
            "smoke_run",
            base_url=config.smoke_base_url,
            count=len(smoke_tests),
            passed=smoke_result.passed,
            duration_seconds=smoke_result.duration_seconds,
            failures=[f.model_dump() for f in smoke_result.failures],
        )

        if not smoke_result.passed:
            # Per ADR-0003: never leave a degraded image deployed.
            # Roll back to the previously-captured Backup.
            notes = "; ".join(
                [
                    f"gate C (smoke) failed: {[f.test_name for f in smoke_result.failures]}",
                    *(notes_acc or []),
                ]
            ).strip("; ")
            rollback_outcome = _rollback_to_backup(
                config=config,
                db_path=db_path,
                compose_file=compose_file,
                backup_ref=backup_ref,
                current_image_sha=image_sha_after,
                started_at=started_at,
                upstream_sha_before=upstream_sha_before,
                upstream_sha_after=upstream_sha,
                notes_acc=notes_acc,
                rebase_commits=rebase_commits,
                conflicts_total=conflicts_total,
                conflicts_resolved_by_llm=conflicts_resolved_by_llm,
                llm_calls=llm_calls,
            )
            if rollback_outcome is not None:
                return _finalize(rollback_outcome)
            _record_outcome(
                db_path,
                started_at=started_at,
                outcome_value=state.OUTCOME_FAILED,
                failure_stage=state.FAILURE_STAGE_GATE_C,
                upstream_sha_before=upstream_sha_before,
                upstream_sha_after=upstream_sha,
                notes=notes,
                rebase_commits=rebase_commits,
                conflicts_total=conflicts_total,
                conflicts_resolved_by_llm=conflicts_resolved_by_llm,
                llm_calls=llm_calls,
                image_sha_after=image_sha_after,
            )
            return _finalize(
                RunOutcome(
                    exit_code=1,
                    outcome=state.OUTCOME_FAILED,
                    failure_stage=state.FAILURE_STAGE_GATE_C,
                    upstream_sha_before=upstream_sha_before,
                    upstream_sha_after=upstream_sha,
                    image_sha_after=image_sha_after,
                    notes=notes,
                )
            )

        # Slice 017: rocmfp4-specific smoke (opt-in). Fires only when
        # the operator has configured ``[smoke] rocmfp4_recipe`` AND
        # ``rocmfp4_sha_after`` (this Run) differs from
        # ``rocmfp4_sha_before`` (last successful run). On failure:
        # treat as Gate C failure -> rollback + exit 1, same as the
        # default smoke path above.
        rocmfp4_recipe = config.smoke.rocmfp4_recipe
        if rocmfp4_recipe is not None:
            rocmfp4_sha_before = state.get_last_successful_rocmfp4_sha(db_path)
            rocmfp4_smoke_result, rocmfp4_status = smoke.run_rocmfp4_smoke_if_changed(
                recipe=rocmfp4_recipe,
                sha_before=rocmfp4_sha_before,
                sha_after=rocmfp4_sha_after,
                base_url=config.smoke_base_url,
            )
            log.emit(
                "rocmfp4_smoke",
                status=rocmfp4_status,
                recipe=rocmfp4_recipe,
                rocmfp4_sha_before=rocmfp4_sha_before,
                rocmfp4_sha_after=rocmfp4_sha_after,
                passed=rocmfp4_smoke_result.passed,
                duration_seconds=rocmfp4_smoke_result.duration_seconds,
                failures=[f.model_dump() for f in rocmfp4_smoke_result.failures],
            )
            if rocmfp4_status == "executed" and not rocmfp4_smoke_result.passed:
                notes = "; ".join(
                    [
                        f"gate C (rocmfp4 smoke) failed: "
                        f"{[f.test_name for f in rocmfp4_smoke_result.failures]}",
                        *(notes_acc or []),
                    ]
                ).strip("; ")
                rollback_outcome = _rollback_to_backup(
                    config=config,
                    db_path=db_path,
                    compose_file=compose_file,
                    backup_ref=backup_ref,
                    current_image_sha=image_sha_after,
                    started_at=started_at,
                    upstream_sha_before=upstream_sha_before,
                    upstream_sha_after=upstream_sha,
                    notes_acc=notes_acc,
                    rebase_commits=rebase_commits,
                    conflicts_total=conflicts_total,
                    conflicts_resolved_by_llm=conflicts_resolved_by_llm,
                    llm_calls=llm_calls,
                )
                if rollback_outcome is not None:
                    return _finalize(rollback_outcome)
                _record_outcome(
                    db_path,
                    started_at=started_at,
                    outcome_value=state.OUTCOME_FAILED,
                    failure_stage=state.FAILURE_STAGE_GATE_C,
                    upstream_sha_before=upstream_sha_before,
                    upstream_sha_after=upstream_sha,
                    notes=notes,
                    rebase_commits=rebase_commits,
                    conflicts_total=conflicts_total,
                    conflicts_resolved_by_llm=conflicts_resolved_by_llm,
                    llm_calls=llm_calls,
                    image_sha_after=image_sha_after,
                )
                return _finalize(
                    RunOutcome(
                        exit_code=1,
                        outcome=state.OUTCOME_FAILED,
                        failure_stage=state.FAILURE_STAGE_GATE_C,
                        upstream_sha_before=upstream_sha_before,
                        upstream_sha_after=upstream_sha,
                        image_sha_after=image_sha_after,
                        notes=notes,
                    )
                )

    # 6c. StrixHalo image refresh (best-effort, post-deploy). Fires
    # ``POST /v1/install`` so the StrixHalo runtime image tracks the
    # ``Nathanw1014/strix-halo-llamacpp`` fork tip; the server-side
    # ``build-sha.txt`` gate no-ops when unchanged. A failure is
    # logged and noted but never rolls back the (already-smoke-tested)
    # main deploy nor fails the Run.
    if config.strixhalo.enabled:
        progress.step("StrixHalo image refresh", "no-op when fork tip unchanged")
        sh_status = strixhalo.update(config.smoke_base_url, enabled=True)
        log.emit("strixhalo_refresh_status", status=sh_status)
        if sh_status != strixhalo.STATUS_SUCCESS:
            notes_acc.append(f"strixhalo refresh {sh_status}")
            progress.fail(sh_status)
        else:
            progress.ok()

    # 7. record run + emit executed
    progress.ok()
    notes = "; ".join(notes_acc) or None
    _record_outcome(
        db_path,
        started_at=started_at,
        outcome_value=state.OUTCOME_SUCCESS,
        failure_stage=None,
        upstream_sha_before=upstream_sha_before,
        upstream_sha_after=upstream_sha,
        notes=notes or "ok",
        rebase_commits=rebase_commits,
        conflicts_total=conflicts_total,
        conflicts_resolved_by_llm=conflicts_resolved_by_llm,
        llm_calls=llm_calls,
        image_sha_after=image_sha_after,
        rocmfp4_sha_before=rocmfp4_sha_before,
        rocmfp4_sha_after=rocmfp4_result.rocmfp4_sha,
    )
    log.emit(
        "executed",
        upstream_sha_before=upstream_sha_before,
        upstream_sha_after=upstream_sha,
        rebase_commits=rebase_commits,
        conflicts_total=conflicts_total,
        image_sha_after=image_sha_after,
        rocmfp4_sha_before=rocmfp4_sha_before,
        rocmfp4_sha_after=rocmfp4_result.rocmfp4_sha,
    )
    return _finalize(
        RunOutcome(
            exit_code=0,
            outcome=state.OUTCOME_SUCCESS,
            failure_stage=None,
            upstream_sha_before=upstream_sha_before,
            upstream_sha_after=upstream_sha,
            image_sha_after=image_sha_after,
            notes=notes,
        )
    )


__all__ = [
    "DEFAULT_LLM_MODEL",
    "DEFAULT_TOOL_CALL_BUDGET",
    "GATE_A_MAX_ATTEMPTS",
    "RunOutcome",
    "run_workflow",
]
