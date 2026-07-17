---
date: 2026-07-13
sequence: 034
slug: run-progress-non-tty-fallback-test-strategy
status: open
wayfinder: grilling
parent: 2026-07-13-028-run-progress-status-wayfinder-map
assignee: lemonade-updater
blocked_by:
  - 2026-07-13-030-run-progress-channel-architecture
---

# Non-TTY fallback & deterministic test strategy

## Question

Decide the non-TTY behaviour and how the `rich` stderr display is tested
deterministically, so "always on, plain-line fallback when stderr isn't a
TTY" holds and the feature is verifiable in CI.

Resolve:

1. **TTY detection.** Confirm the sink detects `sys.stderr.isatty()` (or a
   forced mode) and, when false, renders plain `Step N/M: <label>` lines with
   no spinner / control codes — so a `run` captured to a file by cron or a
   redirect stays readable. Decide whether detection is cached at sink
   creation (030) or re-checked per write.

2. **Forced override.** Whether a hidden escape (`--progress=plain|rich` or an
   env var) is worth adding for debugging, or detection alone suffices
   (recommended: detection alone for v1).

3. **Test strategy.** How to test a `rich` console deterministically: capture
   via `rich.console.Console(file=io.StringIO)` / `rich`'s test helpers, or
   assert on the plain-line fallback by pointing stderr at a pipe. Decide the
   approach and which behaviours get unit tests (step open/close, failure
   mark, TTY vs non-TTY rendering, subprocess tail-on-failure from 031).

4. **Quality gates.** Confirm the standard gates (`ruff`, `pyright`,
   `pytest`) apply and where the new `progress` module + tests live.

HITL grilling; depends on the channel architecture (030).
