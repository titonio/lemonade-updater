# 0004 — Cron-driven daily run + manual CLI invocation; no long-running daemon

**Status:** accepted (2026-06-20)

## Context

The lemonade-updater agent runs on a single host that also serves the
lemonade container. It must wake up daily, check upstream, run the
rebase/build/deploy loop, and exit. It also needs to be invokable on demand.

## Decision

The agent is a stateless CLI tool. A system cron entry invokes it daily
(the schedule is operator-configured, defaulting to off-peak hours). The
same CLI is invokable manually for ad-hoc runs, dry runs, and status
queries. There is no long-running daemon process.

## Considered Options

- **Long-running daemon that polls upstream adaptively.** Rejected: ties
  the agent's lifecycle to a single machine's uptime, requires a process
  supervisor, complicates logging (now you have a daemon log AND cron
  output), and the daily cadence doesn't justify the operational cost.
  The "adaptive backoff after no activity" benefit doesn't apply when the
  cadence is already 24h.
- **Webhook-driven from GitHub (run on push to upstream `main`).** Rejected:
  requires a publicly reachable endpoint or a tunnel (smee.io, ngrok) for
  GitHub to deliver events to a private host. Adds an external dependency
  for marginal latency improvement (24h cron → push-driven ≈ a few hours
  faster at best).
- **GitHub Actions on a self-hosted runner.** Rejected: pulls the agent's
  logic into the GitHub ecosystem, which is wrong for a tool whose primary
  side effects are local (docker compose, local git, local state.db).

## Consequences

- The agent is fully described by its CLI surface (`lemonade-updater run`,
  `lemonade-updater status`, `lemonade-updater dry-run`, etc.). No
  supervisor integration, no signal handling, no daemon lifecycle.
- A reboot of the host costs at most 24h of missed updates — the next
  cron tick resumes. Daemon-state-on-reboot is not a failure mode we have
  to engineer around.
- All state lives in `state.db` (SQLite, per the runtime decision recorded
  elsewhere). The cron job can be safely re-run by hand without coordination.
- Manual CLI invocation is the operator's escape hatch for "the cron job
  is broken but I want to deploy now" — it must accept the same flags and
  produce the same outputs as the cron path. No "manual mode" divergence.