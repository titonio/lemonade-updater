---
session: 2026-06-20-lemonade-updater-design
started: 2026-06-20
closed: 2026-06-20
topic: lemonade-updater
type: session-notes
---

# Session Notes — 2026-06-20-lemonade-updater-design

Closing metadata for the grill session. The mind map itself lives at
`2026-06-20-lemonade-updater-design.mindmap.md`; this file holds everything
that should NOT be rendered into the markmap tree.

## Open Questions (carry-over to next session / next phase)

The following items remained below the 0.70 confidence threshold at session
close (2026-06-20). They are intentionally deferred, not forgotten.

- **Migration path to prod** (Test fixture, 0.30) — explicitly deferred.
  The agent runs the same loop against the real custom branch when
  production time comes. Revisit during Phase 3.
- **Production smoke-test exact prompt + timeout** (Safety, 0.80) —
  fixture default (`/live` + `/v1/models`) is locked; production default
  (`/v1/chat/completions` with tiny prompt) is sketched but needs a
  real-deployed lemonade to validate. Phase 3 work.
- **Auto-revert operator-facing summary** (Safety, 0.70) — current
  contract is JSON-lines log + non-zero exit. A human-readable summary
  line at the top of each run log is an obvious polish; not designed yet.
  Can be added during Phase 3 without re-architecting.
- **Conflict hot-spot prediction** (Custom branch surface, 0.70, w=0.3) —
  skipped for v1. Revisit after 30 days of operation if rebase churn
  becomes painful.
- **Phase 0 conflict archetype specifics** — the 3-5 archetypes (textual
  overlap, rename, delete-vs-modify, add-vs-add, build-flag change) are
  sketched but not enumerated. Concrete list is part of the Phase 0
  implementation, not this design.

## Confidence Trend

| Top-level node                | Start (first round) | After pre-reopen | End |
|-------------------------------|---------------------|------------------|-----|
| Test fixture strategy         | 0.00                | 0.55             | 0.55 |
| Upstream tracking             | 0.00                | 0.70             | 0.70 |
| Custom branch surface         | 0.00                | 0.50             | 0.50 |
| Safety / blast radius         | 0.00                | 0.80             | 0.80 |
| Conflict resolution by LLM    | 0.00                | 0.75             | 0.75 |
| Build & verify                | 0.00                | 0.75             | 0.75 |
| Container deploy              | 0.00                | 0.75             | 0.75 |
| Agent runtime                 | 0.00                | 0.55             | 0.55 |
| Project setup                 | 0.00                | —                | 0.75 |
| Programming language & LLM SDK| 0.00                | —                | 0.85 |
| Coding standards & quality    | 0.00                | —                | 0.85 |
| Deliverables & MVP scope      | 0.00                | —                | 0.70 |
| **Overall (root)**            | 0.00                | 0.50             | 0.85 |

Root climbed from 0.50 to 0.85 once the reopen round resolved the
meta-questions. The remaining 0.30 item (Migration path to prod) is
explicitly deferred to Phase 3 and weighted as a future-state concern,
not an active blocker.

## ADRs written this session

- `docs/adr/0001-no-shell-during-conflict-resolution.md` — LLM resolver
  never gets `run_command`
- `docs/adr/0002-single-mutable-image-tag.md` — `lemonade:current`
  mutable, versioned tags retained
- `docs/adr/0003-no-degraded-deploy-on-unresolvable-conflict.md` — abort
  the whole rebase, no skip-and-continue
- `docs/adr/0004-cron-and-manual-cli-not-daemon.md` — stateless CLI,
  daily cron + manual override

## Other artifacts

- `CONTEXT.md` at repo root — project glossary (Backup, Smoke test, Two-stage
  build, Verification gate, Resolution budget, Mutable tag, Versioned tag,
  Backup, Rollback, Fork, Upstream, Rebase, Run, Resolution attempt, config.ini)
- `fixtures/lemonade/` — real lemonade-server.ai clone (depth=1) for the
  test fixture