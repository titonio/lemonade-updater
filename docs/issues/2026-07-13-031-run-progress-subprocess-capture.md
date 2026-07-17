---
date: 2026-07-13
sequence: 031
slug: run-progress-subprocess-capture
status: open
wayfinder: grilling
parent: 2026-07-13-028-run-progress-status-wayfinder-map
blocked_by:
  - 2026-07-13-030-run-progress-channel-architecture
---

# Long subprocess live capture + spinner

## Question

Decide how the `progress` sink (030) renders the long subprocess stages
live, given that today every long call funnels through 5 centralised
runners and the orchestrator only emits a post-hoc boundary event *after*
the call returns (research 029, §4).

Resolve:

1. **Wrap point.** Which of the 5 runners gets the live-capture wrapper:
   `build._run_subprocess` (cmake/docker build/docker run), `images._run_docker`
   (tag/inspect/rmi), `deploy._run_compose` (upstream + rollback deploy),
   `git_ops._run_git` / `backup._run_git` (fetch/rebase/bundle), and
   `rocmfp4._run` (build-and-stage.sh). Confirm we wrap the runner once
   (single `substep` + spinner) rather than touching each callsite.

2. **Spinner vs. streamed output.** While the subprocess runs, do we show a
   `rich` spinner with the command name, or also stream the subprocess's own
   stdout/stderr live to the run-log file (per the Destination: "captures
   long build subprocess output live to the run log file while showing a
   spinner, and tails it on failure")? Settle how output is tee'd to the
   run-log file without polluting stdout.

3. **Tail-on-failure.** On non-zero exit, what the sink prints to stderr
   (last N lines of captured output) and how it learns those lines from the
   runner.

4. **Stage mapping.** Which runner invocations map to which of the 8 stages
   (Gate A cmake, Gate B docker, Gate C compose, ROCmFP4 build, Backup
   bundle) so `step_started`/`substep` labels are correct.

This is blocked by the channel architecture (030); resolve it before any
implementation slicing.
