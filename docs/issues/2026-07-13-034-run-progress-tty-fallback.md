---
date: 2026-07-13
sequence: 034
slug: run-progress-tty-fallback
status: open
wayfinder: grilling
parent: 2026-07-13-028-run-progress-status-wayfinder-map
blocked_by:
  - 2026-07-13-030-run-progress-channel-architecture
---

# TTY detection & plain-line fallback

## Question

Decide how the `progress` sink (030) learns whether stderr is a TTY and how
it degrades when it isn't, given the Destination rule "always on, with a
plain-line fallback when stderr is not a TTY" and 030 decision 4 (TTY read
once at construction).

Resolve:

1. **Detection point.** Whether `progress.py` inspects `sys.stderr.isatty()`
   at construction (recommended in 030) or receives the flag explicitly from
   `cli.run`. Settle and note any cron/pipe case that must force fallback.

2. **Plain-line rendering.** What the non-TTY path emits: a single
   `step_started` / `step_done` line per stage (no spinner, no live
   redraw), and whether sub-steps collapse to one line each or are suppressed.

3. **Spinner choice.** Which `rich` live construct the TTY path uses
   (`Console.status`, `Progress`, or a manual `Live` spinner) and how it
   coexists with `substep`/`update` calls from leaves (031–033).

4. **Width / carriage handling.** How the plain path avoids `\\r` redraw
   artifacts in a file/pipe and whether elapsed time is still shown.

This is blocked by the channel architecture (030); resolve it before any
implementation slicing.
