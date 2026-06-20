# 0003 — Roll back the whole rebase on unresolvable conflict; no "skip and continue"

**Status:** accepted (2026-06-20)

## Context

When the LLM resolver exhausts its budget on a conflict (15 tool calls +
2 retries) without producing a valid resolution, the agent must choose
between three response postures.

## Decision

The agent aborts the entire rebase with `git rebase --abort` and returns the
fork branch to its pre-rebase state. The cron run exits non-zero. Tomorrow's
run will pick up from a fresh `git fetch` and try again. There is no
"skip the conflicted commit and continue" mode.

## Considered Options

- **Skip the conflicted commit (`git rebase --skip`) and continue the rebase.**
  Rejected: produces a deploy that silently drops the user's custom change
  on that commit. The agent cannot know whether the dropped change was
  load-bearing for the production build. A "deploy a degraded version"
  posture is the kind of thing that causes incidents: the container starts,
  smoke tests pass, but a feature is missing in production until a human
  notices.
- **Halt and notify without aborting the rebase.** Rejected: leaves the
  working copy in a half-rebased state where tomorrow's run cannot start
  cleanly. The next `git rebase` will refuse to proceed until the operator
  manually cleans up. We're choosing to trade operator convenience for
  guaranteed-clean state.

## Consequences

- A daily cadence means a single missed update is cheap — we get another
  chance tomorrow. This makes "abort and try again later" defensible.
- The cron exit code is non-zero on every failure, so any future
  notification plumbing (Telegram, email, pager) can be added without
  re-deciding the success/failure semantics — non-zero always means
  "nothing changed in production today."
- Operators reading run logs should see the distinction between
  "rebase started but conflicted" and "rebase aborted, clean state
  preserved." The log schema must make this clear.
- If the failure mode turns out to be "upstream churn is so high that we
  conflict every day," the right response is to revisit the upstream-tracking
  decision (track a release branch instead of `main`), not to add a
  skip-and-continue mode.