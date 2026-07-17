---
date: 2026-07-13
sequence: 022
slug: rocmfp4-fetch-failure-handling
status: open
wayfinder: grilling
parent: 2026-07-13-020-rocmfp4-local-clone-wayfinder-map
assignee:
blocked_by:
  - 2026-07-13-021-rocmfp4-local-clone-orchestration-and-config-shape
---

# rocmfp4 fetch-failure handling

## Question

When `git fetch` on the rocmfp4 clone fails (network blip, auth, missing
repo), what does the orchestrator do?

- **Abort preflight** (strict: can't guarantee freshness → `outcome=failed`,
  `stage=preflight`, exit 1, no rollback). Preserves always-fresh semantics,
  but a transient network blip aborts the whole daily cron.
- **Proceed with the clone's current HEAD** (lenient: build from whatever SHA
  the clone is already at, record `rocmfp4_sha_after` as that current HEAD,
  emit a warning event). Cron-reliable, but may ship a stale backend when
  upstream has moved and the fetch couldn't reach it.

**Recommendation:** proceed-with-stale + a warning event
`rocmfp4_fetch_failed_using_current` (with the stderr tail). A daily cron that
aborts on transient network blips defeats the "set and forget" property — the
explicit reason ADR-0006's accepted alternative was auto-pull + auto-bump + the
smoke catching breakage, rather than operator-pinned freshness. The rocmfp4
smoke (gated on the SHA change) and Gate B's `binary_sanity` still catch
real breakage. Note: this assumes the dirty-tree guard from
*rocmfp4 dirty-tree guard policy* is independent of the fetch path — confirm
when that ticket resolves.
