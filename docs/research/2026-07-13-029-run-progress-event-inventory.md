# Run-pipeline `log.emit` event inventory (research 029)

**Date:** 2026-07-13
**Author:** research agent (parent session)
**Scope:** Every `log.emit(event, ...)` call that fires during a `lemonade-updater run`,
plus the canonical progress-stage model a future live progress display would render.

> **Critical framing fact (read first).** `workflow._RunLogCapture` (workflow.py:130–220)
> replaces the **module attribute** `log.emit` with a buffer inside `run_workflow`
> (workflow.py:1061). Every event emitted through `log.emit` is therefore **captured and
> flushed only at run end**, prepended by the operator summary line. So today **no event is
> streamed live** — a live progress feature cannot be built by merely consuming these events
> in real time; the capture layer must be made streaming (or bypassed) first.

---

## 1. Event census

Level defaults to `info` unless noted. "Kind" = `boundary` (marks a pipeline step / stage
transition the operator would watch) vs `outcome` (terminal / diagnostic result of a step).

### 1a. Emitted from `workflow.py` (the orchestrator body = the `run` pipeline)

| file:line | event | level | key fields | kind |
|---|---|---|---|---|
| workflow.py:1128 | `fetch_upstream` | info | `upstream_sha` | boundary (stage 1) |
| workflow.py:1134 | `skipped` | info | `reason=upstream_unchanged`, `upstream_sha`, `last_successful_sha` | outcome (short-circuit, terminal) |
| workflow.py:1153 | `capture_backup` | info | `repo`, `ref` | boundary (stage 2) |
| workflow.py:1161 | `start_rebase` | info | `outcome` (RebaseOutcome name), `upstream_sha` | boundary (stage 3) |
| workflow.py:637 | `resolve_conflict` | info | `path` | boundary (per-conflict step start) |
| workflow.py:666 | `resolve_budget_exhausted` | error | `path`, `error` | outcome (terminal) |
| workflow.py:674 | `resolve_failed` | error | `path`, `error` | outcome (terminal) |
| workflow.py:1190 | `resolve_unhandled` | error | `error`, `exc_type` | outcome (terminal) |
| workflow.py:727 | `resolve_abort_failed` | error | `error`, `exc_type` | outcome (terminal) |
| workflow.py:1291 | `gate_a_repair_no_path` | warning | (none) | outcome/info |
| workflow.py:775 | `host_build` | info | `attempt`, `exit_code`, `duration_seconds`, `notes`, `stderr_tail_lines` | boundary (Gate A attempt) |
| workflow.py:792 | `gate_a_repair_failed` | error | `attempt`, `error` | outcome (terminal) |
| workflow.py:1400 | `docker_build` | info | `exit_code`, `duration_seconds`, `notes`, `stderr_tail_lines` | boundary (Gate B) |
| workflow.py:1444 | `binary_sanity` | info | `image`, `ok` | boundary (Gate B sub) |
| workflow.py:1479 | `tag_current` | info | `image` | boundary (Gate B sub) |
| workflow.py:1483 | `prune_old` | info | `keep_last_n` | boundary (Gate B sub) |
| workflow.py:1503 | `smoke_skipped` | info | `reason`, `path` | boundary (Gate C sub) |
| workflow.py:1510 | `smoke_load` | info | `path`, `count` | boundary (Gate C sub) |
| workflow.py:1517 | `compose_up` | info | `project`, `file` | boundary (stage 7 deploy) |
| workflow.py:1570 | `smoke_run` | info | `base_url`, `count`, `passed`, `duration_seconds`, `failures[]` | outcome (Gate C) |
| workflow.py:1646 | `rocmfp4_smoke` | info | `status`, `recipe`, `rocmfp4_sha_before`, `rocmfp4_sha_after`, `passed`, `duration_seconds`, `failures[]` | boundary/outcome (Gate C sub) |
| workflow.py:887 | `rollback_branch` | info | `ref` | boundary (rollback step) |
| workflow.py:889 | `rollback_branch_failed` | error | `error` | outcome (terminal) |
| workflow.py:920 | `rollback_image` | info | `image` | boundary (rollback step) |
| workflow.py:922 | `rollback_image_failed` | error | `error` | outcome (terminal) |
| workflow.py:953 | `rollback_compose_up` | info | `project`, `attempt` | boundary (rollback step) |
| workflow.py:961 | `rollback_compose_up_failed` | error | `attempt`, `error` | outcome (terminal) |
| workflow.py:842 | `rollback_no_previous_image` | error | `current_image_sha` | outcome (terminal) |
| workflow.py:879 | `rollback_same_image` | warning | `sha` | outcome/info |
| workflow.py:1725 | `executed` | info | `upstream_sha_before/after`, `rebase_commits`, `conflicts_total`, `image_sha_after`, `rocmfp4_sha_*` | boundary (final success) |
| workflow.py:607 | `record_run` | info | `outcome`, `failure_stage`, `upstream_sha_after`, `image_sha_after`, `rocmfp4_sha_*` | outcome (state.db write; emitted at EVERY outcome path) |

> `record_run` is emitted by `_record_outcome`, which is called at *every* failure and the
> success path — it is the canonical "this run finished with outcome X, stage Y" signal, but
> it carries no real-time progress; it always lands after the buffered flush.

### 1b. Emitted from `rocmfp4.py` during the run (preflight, stage 4)

| file:line | event | level | key fields | kind |
|---|---|---|---|---|
| rocmfp4.py:107 | `rocmfp4_upstream_sha_lookup_failed` | warning | `repo`, `branch`, `stderr_tail` | outcome (degraded) |
| rocmfp4.py:162 | `preflight_restore_failed` | warning | `stderr_tail` | outcome |
| rocmfp4.py:233 / 247 / 271 / 295 / 338 | `preflight_failed` | error | `stage=rocmfp4_stage`, `exit_code`/`error`, `stderr_tail` | outcome (terminal, preflight) |
| rocmfp4.py:347 | `rocmfp4_bumped` | info | `version`, `rocmfp4_upstream_sha` | boundary (staging success) |

> **Streaming caveat:** `rocmfp4.py` does `from lemonade_updater.log import emit`
> (rocmfp4.py:24) — a **direct function import**. Because `_RunLogCapture` only rebinds the
> *module attribute* `log.emit`, rocmfp4's events **bypass the capture buffer and hit stdout
> live**, interleaved *before* the buffered run log + summary line. So rocmfp4 events are the
> only ones currently streamed, but they arrive out-of-order relative to everything else.

### 1c. Emitted from `resolver/run.py` during conflict resolution (stage 3 sub-loop)

| file:line | event | level | key fields | kind |
|---|---|---|---|---|
| resolver/run.py:174 | `llm_transient_retry` | warning | `path`, `attempt`, `max_attempts` (=3), `exc_type`, `error` (truncated), `backoff_seconds` | sub-step (transient network retry only) |

### 1d. Emitted from `cli.py` (NOT inside the `run_workflow` body)

These fire around the `run` command but outside the captured pipeline; listed for
completeness, not part of the rendered run progress:

| file:line | event | level | notes |
|---|---|---|---|
| cli.py:178 | `config_error` | error | emitted before run starts if config.ini invalid |
| cli.py:326 | `run_failed` | error | top-level LemonadeError wrapper |
| cli.py:221 / 267 / 282 / 293 | `skipped` / `dry_run` / `rocmfp4_smoke` | info | **`dry_run` only** — not emitted on a real `run` |

### 1e. Modules that DO NOT emit anything

`git_ops.py`, `build.py`, `deploy.py`, `smoke.py`, `backup.py`, `images.py` contain **zero**
`log.emit` calls. All their subprocess work (git, cmake, docker, docker compose, HTTP) is
invisible except for the post-hoc events the orchestrator emits *after* they return.

---

## 2. Canonical stage list (grounded in `_run_workflow_body` call order)

Order is taken verbatim from the body of `run_workflow` → `_run_workflow_body`
(workflow.py:1074–1745). Proposed 7 + 1 stages:

| # | Stage | Boundary event(s) actually emitted | Notes |
|---|---|---|---|
| 0 | **Fetch upstream** | `fetch_upstream` | May short-circuit to `skipped` (no stage beyond). |
| 1 | **Backup** | `capture_backup` | Pre-rebase snapshot. |
| 2 | **Rebase (+ conflict resolution)** | `start_rebase`; then per file `resolve_conflict` (loop) | Only emits if `RebaseOutcome.CONFLICT`. No aggregate "rebase complete" event on the clean path. |
| 3 | **ROCmFP4 staging (preflight)** | `rocmfp4_bumped` / `preflight_failed` | Enabled via `[rocmfp4] enabled=true`. No "staging started" event. |
| 4 | **Gate A — host build** | `host_build` (per attempt) | Up to 3 attempts; `gate_a_repair_*` only on failure. |
| 5 | **Gate B — image build** | `docker_build`, `binary_sanity`, `tag_current`, `prune_old` | Four discrete sub-events, no single "gate_b_start/done". |
| 6 | **Gate C — deploy + smoke** | `compose_up`, `smoke_load`/`smoke_skipped`, `smoke_run`, `rocmfp4_smoke` | On failure → rollback events instead of `executed`. |
| 7 | **Done / Rolled-back** | `executed` (+ `record_run`); or `rollback_*` + `record_run` | Terminal. |

### Stages the operator would expect but where NO boundary event exists

- **Rebase completion (clean path).** When `start_rebase` returns `UP_TO_DATE` /
  `FAST_FORWARD` / `CLEAN`, or after the conflict loop finishes, nothing is emitted until
  Gate A. There is no `rebase_complete` / `conflicts_resolved` event — the transition into
  Gate A is inferred only from the first `host_build`.
- **ROCmFP4 staging start.** The long `build-and-stage.sh` (rocmfp4.py:229) begins with no
  event; only success (`rocmfp4_bumped`) or failure (`preflight_failed`) is emitted.
- **Gate A / Gate B / Gate C start.** Each gate emits only its *first work event*
  (`host_build`, `docker_build`, `compose_up`) — there is no explicit `gate_*_started` marker,
  so a display must hard-code "first host_build ⇒ Gate A".
- **No per-total-conflict index.** `resolve_conflict` gives `path` but not "conflict 2 of 5";
  the orchestrator tracks `conflicts_total` only in the final `record_run`/`executed`.
- **No `rollback_started`** event; rollback steps just begin with `rollback_branch`.

---

## 3. Sub-step gaps (signals that do NOT exist today)

### 3a. Per-conflict / per-attempt resolution progress

- `resolve_conflict` (workflow.py:637) emits **only `path`** — no conflict index, no attempt
  number, no tool-call counter.
- Inside the resolver (`resolver/run.py`), `run_resolution` loops over attempts
  (`max_attempts`, default 3 in the resolver; the orchestrator sets `max_attempts=1` per
  conflict at workflow.py:1053, with Gate A retries handled separately). The **only**
  sub-step event is `llm_transient_retry` (resolver/run.py:174), which fires solely on
  transient network/5xx errors — **not** on each logical attempt or each LLM tool call.
- **Conflicted file path + attempt number are NOT both exposed at the same event.** `path`
  appears on `resolve_conflict` (orchestrator) and on `llm_transient_retry` (resolver), but
  the logical attempt index within `run_resolution` is never emitted as a standalone signal.
  There is no event for "starting attempt N for file X", nor for individual tool calls
  (read_file / git_blame / etc.) — the long "LLM thinking" loop is entirely silent.
- The Gate A fix-up path re-invokes the resolver via `conflict_repair_callback`
  (workflow.py:1290 `gate_a_repair_no_path`), which emits only a generic warning with **no
  path and no attempt context**.

### 3b. Backup-capture progress

- `capture_backup` (workflow.py:1153) emits only the final `ref` name. The snapshot work
  (docker image tag capture + `git bundle`) inside `backup.capture_backup` (backup.py:68) is
  silent — no progress events for the (potentially slow) bundle/image operations.

### 3c. What a live display would need that is missing

- A "current stage" pulse is derivable only by mapping the *next* emitted event to a stage;
  there is no heartbeat / keepalive while a long subprocess blocks.
- No "elapsed / ETA" field on any boundary event (only `duration_seconds` *after* a
  subprocess completes).
- No structured `stage` field on any event — stages are inferred from event *names*, not an
  explicit `stage=` value (exception: `preflight_failed` carries `stage="rocmfp4_stage"`).

---

## 4. Long subprocess boundaries (cmake / docker / docker compose)

All long work shells out via a small set of **centralised** runners. The orchestrator emits
its boundary event *only after* the call returns (post-hoc, with `duration_seconds`) — so
during the call there is no live signal and no stdout/stderr stream for a spinner.

| Subprocess | Command | Centralised callsite | Emitted boundary event (after return) |
|---|---|---|---|
| Fetch | `git fetch` + `git rev-parse` | `git_ops._run_git` (git_ops.py:29) | `fetch_upstream` |
| Rebase | `git rebase` | `git_ops._run_git` | `start_rebase` |
| Backup | `git bundle` / commit (capture) | `backup._run_git` (backup.py:58) | `capture_backup` |
| **ROCmFP4 build** | `bash scripts/build-llamacpp-rocmfp4/build-and-stage.sh` | `rocmfp4._run` (rocmfp4.py:169) | `rocmfp4_bumped` / `preflight_failed` (**no start event**) |
| **Gate A** | `cmake --build build` | `build._run_subprocess` (build.py:84) | `host_build` |
| **Gate B** | `docker build -t lemonade:<sha> .` | `build._run_subprocess` (build.py:84) | `docker_build` |
| **Gate B sanity** | `docker run --rm <img> lemond --help` | `build._run_subprocess` (build.py:84) | `binary_sanity` |
| **Gate B tag/prune/inspect** | `docker tag` / `docker inspect` / `docker images` / `docker rmi` | `images._run_docker` (images.py:40) + `git_ops._run_docker` | `tag_current`, `prune_old` |
| **Gate C deploy** | `docker compose -p <p> -f <f> up -d` | `deploy._run_compose` (deploy.py:32) | `compose_up` |
| **Rollback deploy** | `docker compose up -d` (retry) | `deploy._run_compose` | `rollback_compose_up` |
| Smoke | HTTP `requests` (no shell) | `smoke.run_tests` (smoke.py:179) | `smoke_run`, `rocmfp4_smoke` |

**Centralisation verdict:** Good news for instrumenting. cmake + docker build + docker run
all funnel through `build._run_subprocess`; docker tag/inspect/rmi through `images._run_docker`
(or `git_ops._run_docker` for the older, unused `tag_image`/`prune_images`); compose through
`deploy._run_compose`; git through `git_ops._run_git` / `backup._run_git`; ROCmFP4 through
`rocmfp4._run`. To get live capture + a spinner, wrap these five runners to emit a
`*_started` event and stream stdout/stderr — rather than touching every call site.

**Bad news:** every one of these blockers is synchronous and the only event fires *after*
completion, so the live display cannot show intermediate progress of a single build without
wrapping the runner (and, for the buffered path, escaping `_RunLogCapture`).

---

## 5. Summary for the feature build

1. Events today are **buffered, not streamed** (`_RunLogCapture`). Live progress requires
   either disabling capture for interactive runs or making the capture layer flush
   incrementally. rocmfp4 events already bypass capture and stream.
2. Stages are **implicit** (event-name → stage map). Recommend adding an explicit `stage=`
   field to every boundary event so a display can render without a hardcoded name table.
3. Missing boundary events: rebase-complete, gate-start markers, rocmfp4-staging-start,
   rollback-start, backup-progress.
4. Missing sub-step signals: per-conflict index, per-attempt number + attempt-path pairing,
   per-tool-call ticks, LLM "thinking" heartbeat, and live stdout for the long cmake/docker
   subprocesses (centralised in 5 runners, easy to wrap).
